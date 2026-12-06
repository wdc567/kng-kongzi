# KnG（Knowledge and Generation）

KnG 是一个文档知识库。它可以解析本地文件、建立向量索引和知识图谱，并通过网页提供带来源的问答。

## 项目结构

~~~text
kng-kongzi/
├── kng_server.py          # Web 启动入口
├── kng.py                 # 独立命令行入口
├── kng_scan.py            # 独立扫描入口
├── admin_recovery.py      # 管理员密码恢复入口
├── office_file_converter.py # 旧版 Office 转换入口
├── kng_app/               # KnG 后端实现
│   ├── server.py         # 服务启动和应用组装
│   ├── api.py            # 扫描、文件管理、图谱和问答接口
│   ├── web.py            # Web 静态资源和 Vite 开发代理
│   ├── core.py           # 知识库初始化、文档处理和查询编排
│   ├── scan.py           # 扫描子进程和进度回调
│   ├── bm25_index.py     # 关键词索引
│   ├── query_rewrite.py  # 查询改写
│   ├── retrieval_utils.py # 召回结果合并、筛选和引用处理
│   ├── auth_db.py        # 用户、权限和登录会话
│   └── chat_db.py        # 对话记录的 MySQL 存储
├── raganything/          # 文档解析、分块和多模态处理
├── lightrag/             # 实体关系提取、图谱检索和存储适配
│   └── kg/               # NanoVectorDB、Qdrant、JSON 和 NetworkX
├── web/                  # React、TypeScript 和 Vite
│   ├── src/              # 网页界面、API 客户端和前端状态
│   └── openapi_spec.yaml # API 规范
├── scripts/              # 向量索引迁移脚本
├── tests/                # Python 测试
├── env.example           # 本地环境配置模板
├── pyproject.toml        # Python 依赖配置
└── uv.lock               # Python 依赖锁文件
~~~

扫描依次经过 本地文档 → MinerU 或 Docling 解析 → RAGAnything 分块 → LightRAG 构建索引和图谱。原始文档放在 `input/`，知识库写入 `data/`。这两个目录由本机使用者建立和维护。

## 本地启动

准备 Python 3.11、uv、Node.js 22.12 或更新版本，以及可用的 MySQL。以下命令以 PowerShell 为例。

~~~powershell
uv sync --locked
npm --prefix web ci
npm --prefix web run build
Copy-Item env.example .env
New-Item -ItemType Directory -Force input
~~~

1. 在 `.env` 中填写 MySQL 连接，以及 LLM 和 **1024 维 embedding** 模型的服务地址与凭据。MySQL 账号需要能够初始化应用数据库和表。默认使用 NanoVectorDB。
2. 如有现成的 MinerU 和 Docling 服务，填写 `MINERU_API_URL`、`DOCLING_API_URL`。如需在本机运行解析器，执行 `uv sync --group local --locked`，并准备相应模型。使用本地 MinerU 模型目录时，将 `mineru.json.example` 复制为 `mineru.json`，再填写模型路径。处理旧版 Office 文件需要 LibreOffice。
3. 将文档放入 `input/`，启动服务。

~~~powershell
uv run --locked python kng_server.py ./input --data-dir ./data --host 127.0.0.1
~~~

打开 [本地登录页](http://127.0.0.1:50000/login)。空库中注册的第一个账号为管理员。登录后启动扫描，处理完成后即可在对话中提问。

完整评估功能通过 `KNG_EVALUATION_RULES_JSON` 加载本地规则。规则格式见 [示例](evaluation_rules.example.json)。

## 开发与运维

- **Web 热更新** 运行 `npm --prefix web run dev`，并在 `.env` 中设置 `KNG_WEB_DEV_URL=http://localhost:51730` 后重启后端。使用构建后的网页时将该变量留空。
- **Python 测试** 先运行 `uv sync --group dev --locked`，再运行 `uv run pytest tests`。
- **旧版 Office 文档** 安装 LibreOffice 后，可用 `uv run python office_file_converter.py ./input --dry-run` 预览转换。启动服务时可加 `--no-office-conversion` 跳过自动转换。
- **管理员密码恢复** 在部署机器运行 `uv run python admin_recovery.py`，按提示设置新密码。存在多个管理员时用 `--username` 选择账号。
- **语言检测** 在 `env.example` 中查看 `AUTO_DETECT_LANGUAGE`、`LANGUAGE_DETECTION_METHOD` 和 `DEFAULT_LANGUAGE`。实现位于 [raganything/language_detection.py](raganything/language_detection.py)。

进一步阅读 [设计文档](DESIGN.md)、[仓库开发约定](AGENTS.md)、[可选的 Qdrant 迁移说明](QDRANT_MIGRATION.md) 和 [第三方源码说明](THIRD_PARTY_NOTICES.md)。
