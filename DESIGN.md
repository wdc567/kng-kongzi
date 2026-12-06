# KnG 核心功能设计文档

## 1. 文档目的

本文档描述 KnG（Knowledge and Generation System）当前核心功能的设计、数据流、关键约束和运维边界，主要面向后续开发、测试、部署和故障排查人员。

本文重点覆盖：

1. 文档扫描、过滤与增量更新；
2. PDF、Word、表格及其他文件的解析；
3. 文本切块、实体关系提取及批量合并；
4. 精准检索、相关检索与扩展检索；
5. NanoVectorDB 与 Qdrant 向量存储；
6. 扫描子进程、进度回调和状态恢复；
7. 强制解析、文件标注等高风险操作的保护。

## 2. 系统定位与设计原则

KnG 是一个面向本地文件目录的文档知识库系统。系统将输入文件解析为文本块，通过 LightRAG 提取实体和关系，并同时建立关键词索引、向量索引和知识图谱，最后为问答、文件检索和图谱查看提供依据。

核心设计原则如下：

- **原始文件与索引分离**：`input/` 保存原始材料，`data/` 保存可重建的索引及运行状态。
- **默认增量更新**：普通扫描不得因为代码替换或服务重启而重建整个知识库。
- **有证据才标记成功**：文档必须完成正文和存储元数据写入，才能进入 `processed` 状态。
- **解析与 API 服务隔离**：大规模扫描运行在独立子进程中，避免阻塞 Web API。
- **多路召回、统一去重**：相关检索融合关键词和向量结果，知识图谱作为补充证据。
- **危险操作显式确认**：清空知识库和清除标注均需要二次确认。
- **可迁移、可回滚**：向量数据库切换不删除原 NanoVectorDB 文件，迁移失败时可立即回退。

## 3. 总体架构

```mermaid
flowchart LR
    UI[React Web UI] --> API[FastAPI / kng_app/api.py]
    API --> SCAN[kng_app.scan 扫描子进程]
    SCAN --> ROUTER[Hybrid Parser]
    ROUTER --> MINERU[MinerU\nPDF 等格式]
    ROUTER --> DOCLING[Docling\nWord/PPT/HTML]
    ROUTER --> TABULAR[表格文件直读\nCSV/TSV/XLS/XLSX]
    MINERU --> NORMALIZE[内容标准化]
    DOCLING --> NORMALIZE
    TABULAR --> NORMALIZE
    NORMALIZE --> CHUNK[文本切块]
    CHUNK --> EXTRACT[LLM 实体关系提取]
    EXTRACT --> MERGE[实体关系批量合并]
    MERGE --> KV[JSON KV 存储]
    MERGE --> GRAPH[GraphML 知识图谱]
    MERGE --> VECTOR[NanoVectorDB 或 Qdrant]
    CHUNK --> BM25[BM25 关键词索引]
    API --> RETRIEVAL[检索编排]
    KV --> RETRIEVAL
    GRAPH --> RETRIEVAL
    VECTOR --> RETRIEVAL
    BM25 --> RETRIEVAL
    RETRIEVAL --> UI
```

### 3.1 核心模块职责

| 模块 | 职责 |
| --- | --- |
| `kng_app/server.py` | 读取启动参数、初始化 KnG、组装 FastAPI、启动 Uvicorn |
| `kng_app/api.py` | REST/SSE/WebSocket 接口、扫描子进程管理、检索编排、文件和标注接口 |
| `kng_app/scan.py` | 在独立进程中执行扫描或临时文件问答，并向主服务回报进度 |
| `kng_app/core.py` | KnG 核心对象、RAG 初始化、扫描调度、状态持久化、查询入口 |
| `raganything/parser.py` | MinerU、Docling 及 HybridParser 路由 |
| `raganything/batch.py` | 文件发现、过滤、增量预检、并发处理和删除文件清理 |
| `raganything/processor.py` | 内容标准化、切块、文本和多模态内容入库 |
| `lightrag/operate.py` | 实体关系提取、合并、图存储及向量写入 |
| `bm25_index.py` | 文本块 BM25 索引的构建、持久化和查询 |
| `retrieval_utils.py` | 精准匹配、检索结果过滤、去重和引用生成 |
| `web/` | 文件管理、解析状态、检索问答、图谱和标注界面 |

## 4. 文档扫描与增量更新

### 4.1 文件发现

系统递归遍历输入目录，只选择扩展名在支持列表中的普通文件。扩展名比较不区分大小写，因而 `.PDF` 和 `.pdf` 行为一致。

Hybrid 模式额外允许独立图片文件：`.jpg`、`.jpeg`、`.png`、`.bmp`、`.tiff`、`.tif`、`.gif`、`.webp`。非 Hybrid 模式不主动发现这些独立图片。

发现文件后依次执行以下过滤：

1. 排除 `data_dir` 和显式配置的排除目录；
2. 排除系统识别出的评价采分点 Excel 文件；
3. 排除路径任意组成部分命中正则表达式的文件；
4. 对相同文件名去重，只保留一个候选文件。

文件名去重意味着不同子目录下的同名文件不会同时入库。这是当前数据模型的重要约束，部署前应避免输入目录存在业务上不同但文件名相同的材料。

### 4.2 增量预检

普通扫描在调用解析器之前执行预检。系统为每个候选文件计算源文件指纹，并比较已有文档的：

- SHA-256；
- 文件大小；
- 相对路径；
- 解析配置签名；
- 文档状态；
- full document、KV chunk、vector chunk 的完整性；
- chunk 数量、归属关系和顺序索引的一致性。

判断结果如下：

| 情况 | 行为 |
| --- | --- |
| 文件未入库 | 解析并入库 |
| 上次状态为 `failed` 或未完成 | 清理旧记录后重新解析 |
| 文件内容或相对路径改变 | 清理旧记录后重新解析 |
| 解析配置签名改变 | 清理旧记录后重新解析 |
| 索引记录缺失或不一致 | 清理损坏记录后重新解析 |
| 文件、配置和存储均健康 | 在解析器启动前直接跳过 |
| 已入库文件从输入目录删除 | 删除其文档、chunk、图和向量记录 |

因此，普通代码更新和服务重启本身不会触发全库重建。已经健康并标记为 `processed` 的文件，只有源文件、解析配置或存储健康状态发生变化时才会重新处理。

### 4.3 普通扫描与强制解析

普通扫描是生产环境的默认操作。它只处理增量预检选出的文件。

强制解析是全库级破坏性操作，会清空：

- full documents 和 text chunks；
- doc status；
- 实体、关系及其来源映射；
- 图谱数据；
- 实体、关系和 chunk 向量；
- LLM 响应缓存；
- 解析缓存。

随后系统删除数据目录并从 `input/` 重新建立整个知识库。前端必须展示二次确认，并明确提示“删除全部已有数据”。强制解析不等同于“仅重新解析当前文件”。

## 5. 文档解析设计

### 5.1 解析路由

默认解析器为 `hybrid`：

| 文件类型 | 处理路径 |
| --- | --- |
| `.doc/.docx/.ppt/.pptx/.html/.htm` | Docling |
| PDF 及其他 MinerU 支持格式 | MinerU |
| `.csv/.tsv/.xls/.xlsx` | 跳过 MinerU/Docling，按行直接转成文本块 |
| 独立图片（仅 Hybrid 扫描发现） | 保留的图片转 PDF/图片解析流程 |

旧版 Office 文件在服务初始化和扫描前由 LibreOffice 转换：`.doc → .docx`、`.ppt → .pptx`、`.xls → .xlsx`。原文件默认归档到输入目录旁的备份目录。

MinerU 和 Docling 均支持本地模式与远程 HTTP 服务模式。配置了 `MINERU_API_URL` 或 `DOCLING_API_URL` 时，解析请求发往对应服务；未配置时使用本地安装的解析能力。

### 5.2 Word/PDF 表格纯文本策略

当前生产策略是关闭表格多模态处理。此时 PDF、DOC、DOCX 中的每一个表格，无论文件是否同时包含普通正文，都在内容分离前转换为普通文本项。

文本组合顺序为：

1. 表格标题；
2. 表格主体；
3. 表格脚注。

HTML 表格会去除标签并保留可读文本；二维行列数据使用换行和制表符表达。转换后的文本与普通正文一起进入切块和 LightRAG，不调用表格 VLM，也不保留复杂的单元格结构。

如果解析器没有提取出有效表格主体，系统不会仅凭标题把该表格标记为成功文本。这样可以避免空文档被错误记录为 `processed`。

该策略的设计目标是：

- 在没有 VLM 的部署中仍能检索表格文字；
- 解决只有一个表格的 PDF 无正文可入库问题；
- 统一纯表格文件和“正文＋表格”文件的行为；
- 避免表格多模态模型调用和额外费用。

关闭图片或公式处理时，系统也不会调用对应的多模态处理器；若解析结果中已有可用标题、说明或原始文本，则把这些内容附加到文本上下文中。

### 5.3 成功状态判定

解析器成功返回不代表文档已经成功入库。完整成功条件至少包括：

1. 产生可入库的文本块，或被明确记录为允许的无文本完成类型；
2. full document 写入成功；
3. KV chunk 和向量 chunk 写入成功；
4. doc status 元数据写入成功；
5. 最终状态达到 `processed`。

若最终元数据检查未通过，系统抛出 `Document insertion did not reach processed state`，并将预处理状态记录标记为 `failed`。下一次普通扫描会重新处理该文件。

## 6. 知识构建与实体关系合并

### 6.1 处理阶段

单个文档的主要处理阶段为：

1. 文档解析；
2. 内容分离和文本切块；
3. chunk 向量写入；
4. LLM 从 chunk 提取实体和关系；
5. 实体合并；
6. 关系合并；
7. 图谱、KV 和向量存储持久化。

实体关系合并通常比单次解析更慢，原因是它需要读取已有图节点或边、合并大量来源 chunk、处理描述摘要，并更新多种存储。随着知识库增长，高频公共实体和关系的来源数不断增加，合并成本也会增加。

### 6.2 批量向量写入

当前实现将实体和关系的向量更新从逐条写入改为有界批量写入：

- `ENTITY_VDB_BATCH_SIZE`：实体向量批次大小，默认建议值为 `100`；
- `RELATIONSHIP_VDB_BATCH_SIZE`：关系向量批次大小，默认建议值为 `100`。

合并过程先完成图/KV 数据计算，再收集待更新的向量记录分批嵌入和 upsert。若批量写入失败，代码保留回退处理，以降低单批异常导致整个文件失败的概率。

批量化主要减少：

- embedding 函数调用次数；
- NanoVectorDB JSON 重写次数；
- Qdrant HTTP upsert 次数；
- 大规模公共实体和关系合并时的固定开销。

批次不宜无限增大。批次过大会增加单次内存占用、请求体大小和失败重试成本。

## 7. 检索设计

系统对用户展示三种检索方式，内部值分别为 `exact`、`semantic` 和 `expanded`。

### 7.1 精准检索

精准检索用于查找与用户输入高度接近的原文片段，不自动退化为普通语义相关结果。

处理流程：

1. 使用 BM25 召回候选 chunk；
2. BM25 无候选时，允许使用向量检索作为候选召回兜底；
3. 对候选 chunk 做 Unicode NFKC、大小写和非字母数字字符归一化；
4. 完全包含时直接记为 `1.0`；
5. 否则计算用户字符串与候选子串的字符编辑相似度；
6. 只保留相似度达到阈值的 chunk；
7. 对重叠片段和同名文件副本去重，并生成引用。

默认阈值为：

```dotenv
KNG_EXACT_MATCH_THRESHOLD=0.9
```

这意味着是否容忍一个、两个或更多错字，不由固定错字数量决定，而由错误字符数相对于查询长度的比例决定。查询越长，在仍达到 90% 相似度的情况下可容忍的绝对错误数越多。

### 7.2 相关检索

相关检索以用户问题的单次改写结果作为主查询，并行执行：

- LightRAG 向量/本地检索；
- BM25 关键词检索；
- 按需执行的知识图谱检索。

融合权重中，向量路线和 BM25 路线为主要来源，图检索权重较低，作为补充证据。融合后按 chunk ID 或内容去重，再执行路径排除和数量截断。启用 rerank 时，融合结果进入最终重排；rerank 失败则保留稳定的融合排序。

该模式解决两类问题：

- 向量检索擅长语义近似，但可能漏掉专有名词、编号和精确关键词；
- BM25 擅长字面关键词，但可能漏掉表达方式不同的相关内容。

### 7.3 扩展检索

扩展检索保留现有多查询逻辑。系统根据原始问题生成多个扩展查询，对每个查询执行本地召回，并将结果融合。相较相关检索，它使用更大的证据容量，适合问题表述较宽、同义表达较多或需要跨材料覆盖的场景。

扩展检索仍保留原始查询的基线结果，避免扩展查询偏离用户意图。启用 rerank 时由最终重排决定主要顺序；未启用或重排失败时优先保留稳定的基线覆盖。

### 7.4 图检索定位

知识图谱不是相关检索的唯一依据。其作用是补充：

- 与命中实体相邻的关系；
- 由实体或关系反查的来源 chunk；
- 可展示的实体和关系引用。

当 `skip_entity_extraction=true` 时，知识库没有完整图谱，查询自动切换到以 chunk 为基础的 `naive` 路径。

## 8. 向量存储设计

### 8.1 存储范围

向量存储包含三个命名空间：

- entities；
- relationships；
- chunks。

切换到 Qdrant 只迁移这三类向量。JSON KV、文档状态、解析缓存、BM25 索引和 GraphML 图谱继续保存在原数据目录。

### 8.2 默认后端

若 `.env` 未设置 `KNG_VECTOR_STORAGE`，系统默认使用：

```dotenv
KNG_VECTOR_STORAGE=NanoVectorDBStorage
```

只有明确配置 `QdrantVectorDBStorage` 并重启服务后，新查询和新写入才会使用 Qdrant。

### 8.3 Qdrant 迁移约束

迁移流程必须遵守以下顺序：

1. 停止扫描和 KnG 服务，确保没有进程写向量数据；
2. 启动并验证 Qdrant；
3. 使用迁移脚本 `--dry-run` 流式校验三份 NanoVectorDB JSON；
4. 执行正式迁移；
5. 核对 entities、relationships、chunks 的源端和目标端数量；
6. 修改 `.env`；
7. 重启 KnG；
8. 验证一次检索和一次小规模增量解析。

迁移脚本直接复制已有向量，不重新调用 embedding API；点 ID 是确定性的，中断后可以安全重跑。迁移稳定前不得删除 `vdb_entities.json`、`vdb_relationships.json` 和 `vdb_chunks.json`，它们同时承担回滚副本角色。

## 9. 扫描进程与状态管理

### 9.1 子进程模型

点击解析后，主服务不直接执行耗时扫描，而是启动：

```text
python -m kng_app.scan <input_dir> --data-dir <data_dir> ...
```

主服务负责：

- 检查当前是否已有扫描；
- 生成扫描 session ID；
- 把模型和解析配置传给子进程；
- 读取子进程标准输出；
- 接收进度、完成和错误回调；
- 子进程退出后重新加载持久化数据。

主服务在子进程完全退出前保持扫描占用状态，防止扫描收尾阶段同时接受其他写操作。

### 9.2 内部回调和公网流量保护

扫描进度与临时问答回调是同一台服务器内的进程通信，必须走回环地址：

```dotenv
KNG_INTERNAL_CALLBACK_URL=http://127.0.0.1:50000
```

未配置时也默认使用回环地址。服务不得从浏览器请求的公共 Host 推导回调 URL，否则每次进度上报可能绕经公网 IP，产生无必要的阿里云公网流量。

### 9.3 状态持久化

扫描状态写入：

```text
data/kng_status/status.json
```

写入采用临时文件加原子替换，保存扫描起止时间、错误、总体进度、当前文件及各阶段进度。

服务启动时会加载历史状态用于界面显示，但如果上一次退出时保存为 `scanning=true`，当前实现会清除该陈旧状态，不自动续跑。用户确认运行环境和数据状态后再手动发起普通扫描。

## 10. 文件标注与高风险操作保护

### 10.1 文件标注

标注按逻辑文件和用户归属存入 MySQL。普通用户只能修改或删除自己创建的标注，并可根据个人配置决定是否显示其他用户标注。

“清除当前文件所有标注”实际只替换当前用户在当前文件上的标注集合，不删除其他用户的标注。前端在执行前显示二次确认，并明确说明操作不可撤销。

### 10.2 强制解析

“强制解析（删除全部数据）”是全局知识库操作，不是当前文件操作。前端通过确认对话框阻止误触；后端仍以 `is_force=true` 作为唯一执行依据。

建议生产部署同时采用以下保护：

- 操作前创建服务器快照或完整数据备份；
- 确认没有正在运行的 `kng_app.scan` 或 `kng_scan.py`；
- 记录操作人和执行时间；
- 强制解析期间禁止上传或修改输入文件；
- 完成后核对总文件数、失败数和检索结果。

## 11. 数据目录与一致性边界

默认数据布局如下：

```text
data/
├── kng_storage/
│   ├── kv_store_full_docs.json
│   ├── kv_store_text_chunks.json
│   ├── kv_store_doc_status.json
│   ├── kv_store_full_entities.json
│   ├── kv_store_full_relations.json
│   ├── kv_store_entity_chunks.json
│   ├── kv_store_relation_chunks.json
│   ├── vdb_entities.json
│   ├── vdb_relationships.json
│   ├── vdb_chunks.json
│   ├── bm25_chunks_index.json
│   └── graph_chunk_entity_relation.graphml
├── kng_status/status.json
└── bot_workspace/
```

生产环境必须遵守单写者原则：同一个 `data_dir` 不允许两个扫描进程或扫描与迁移脚本同时写入。LightRAG 的部分锁是进程内锁，不能保证跨进程并发写入安全。

## 12. 关键配置

| 配置 | 默认/建议 | 说明 |
| --- | --- | --- |
| `PARSER` | `hybrid` | 文档解析路由 |
| `MINERU_API_URL` | 空 | 远程 MinerU 服务地址 |
| `DOCLING_API_URL` | 空 | 远程 Docling 服务地址 |
| `KNG_VECTOR_STORAGE` | `NanoVectorDBStorage` | 向量存储实现 |
| `QDRANT_URL` | `http://127.0.0.1:6333` | Qdrant 服务地址 |
| `QDRANT_WORKSPACE` | `_` | Qdrant 租户标识，迁移与运行必须一致 |
| `QDRANT_HNSW_EF` | `128` | Qdrant ANN 查询参数 |
| `ENTITY_VDB_BATCH_SIZE` | `100` | 实体向量写入批次 |
| `RELATIONSHIP_VDB_BATCH_SIZE` | `100` | 关系向量写入批次 |
| `KNG_EXACT_MATCH_THRESHOLD` | `0.9` | 精准检索字符相似度阈值 |
| `KNG_INTERNAL_CALLBACK_URL` | `http://127.0.0.1:50000` | 本机子进程回调地址 |
| `KNG_LOG_LEVEL` | `INFO` | 日志级别 |
| `LOG_MAX_BYTES` | `10MB` | 单个日志文件上限 |
| `LOG_BACKUP_COUNT` | `5` | 日志轮转保留数量 |

模型参数采用“专用配置优先、通用配置兜底”的层级，例如 `KNG_EMBED_API_KEY` 优先于 `KNG_OPENAI_API_KEY`，`KNG_EMBED_BASE_URL` 优先于 `KNG_BASE_URL`。

## 13. 主要故障场景

| 现象 | 优先检查 |
| --- | --- |
| `Document insertion did not reach processed state` | 解析是否产生正文、chunk 是否成功写入、doc status 和向量存储是否一致 |
| 纯表格 PDF 失败 | 是否部署了表格纯文本转换代码；是否对旧 `processed` 文件执行了选择性重解析 |
| 实体或关系合并越来越慢 | 高频实体来源数、关系数量、批量写入配置、NanoVectorDB JSON 规模 |
| Qdrant 启动后仍写 NanoVectorDB | `.env` 是否明确设置 `KNG_VECTOR_STORAGE=QdrantVectorDBStorage`，服务是否重启 |
| 解析消耗大量公网流量 | 内部回调是否为 `127.0.0.1`，远程 MinerU/模型 API 是否位于公网 |
| 服务重启后显示旧扫描进度 | `status.json` 保存的是历史状态；当前启动会清除陈旧 scanning 标志但保留进度供查看 |
| 普通扫描没有重新处理旧文件 | 文件仍为健康 `processed` 且指纹和配置签名未改变；需要选择性清理或强制解析 |

## 14. 测试与验收建议

每次修改核心流程后至少执行：

```powershell
.\.venv\Scripts\python.exe -m pytest tests -q
```

发布前的最小验收集合：

1. 服务能够初始化并监听 `50000`；
2. 普通扫描只处理新增、失败或改变的文件；
3. 纯表格 PDF 和“正文＋表格”PDF/DOCX 能以纯文本完成入库；
4. 表格处理关闭时日志中没有表格 VLM 调用；
5. 精准检索可容忍达到阈值的错字并拒绝低于阈值的候选；
6. 相关检索同时出现 BM25 和向量召回结果；
7. 强制解析和清除标注按钮均显示二次确认；
8. 扫描回调连接目标为 `127.0.0.1:50000`；
9. 若启用 Qdrant，三类 collection 数量与迁移源一致，新文件解析后数量增加；
10. 服务重启后能够查询既有数据，且不会自动发起全库扫描。

## 15. 当前限制与后续演进

- 当前同名文件去重以文件名为核心，不适合大量不同目录存在同名业务文件的场景；后续可改为规范化相对路径作为唯一身份。
- NanoVectorDB 的大 JSON 文件会随着实体关系增长而增加写入成本；生产规模继续扩大时应迁移到独立 Qdrant 服务。
- 关闭表格处理后只保留纯文本，不保存合并单元格、行列层级等结构信息。
- 已经健康入库的旧文件不会仅因代码逻辑升级自动重建；后续可在解析配置签名中加入明确的处理版本号，实现可控迁移。
- 扫描与知识库写入仍遵循单写者模型；若未来需要多实例部署，应引入跨进程或分布式写锁。

