# Knowledge and Generation System（KnG）

## 本地启动

准备 Python 3.11、uv、Node.js 22.12 或更新版本，以及本地 MySQL。以下命令以 PowerShell 为例。

~~~powershell
uv sync --locked
npm --prefix web ci
npm --prefix web run build
Copy-Item env.example .env
New-Item -ItemType Directory -Force input
~~~

1. 在本机 .env 中填写 MySQL 连接以及 LLM 和 1024 维 embedding 模型的服务地址和凭据。MySQL 账号需要能够初始化应用数据库和表。默认使用 NanoVectorDB；构建后的网页由 KnG 服务提供，无需填写 KNG_WEB_DEV_URL。
2. 已有 MinerU 和 Docling 服务时填写 MINERU_API_URL、DOCLING_API_URL。要在本地运行解析器，执行 uv sync --group local --locked，并根据 MinerU 的配置准备模型。使用本地模型目录时，将 mineru.json.example 复制为 mineru.json 后填写路径。处理旧版 Office 文件时安装 LibreOffice。
3. 把自己的文档放入 input/，启动服务。

~~~powershell
uv run --locked python kng_server.py ./input --data-dir ./data --host 127.0.0.1
~~~

打开 [本地登录页](http://127.0.0.1:50000/login)。空库中注册的第一个账号即管理员。登录后可启动扫描。

文档、运行配置和知识库保存在本机。完整评估功能通过 KNG_EVALUATION_RULES_JSON 加载自己的规则，可参考 evaluation_rules.example.json。

### 旧版 Office 文件自动转换

通过 `kng_server.py` 启动服务时，系统会在初始化和扫描前自动使用 LibreOffice 转换旧版 Office 文件：

| 旧格式 | 转换后的格式 |
| --- | --- |
| `.doc` | `.docx` |
| `.ppt` | `.pptx` |
| `.xls` | `.xlsx` |

- 转换成功后，旧文件默认归档到输入目录旁的 `<input目录名>_legacy_office_backup`。
- 转换失败时保留旧文件，不影响服务启动。
- 文件发生转换后，服务会自动执行一次非强制增量扫描以更新知识库。
- 采分点表格匹配会忽略 `.doc/.docx`、`.ppt/.pptx`、`.xls/.xlsx` 的差异，表格中的旧文件名无需修改。

```bash
# 预览转换计划
python office_file_converter.py ./input --dry-run

# 手动执行转换
python office_file_converter.py ./input

# 启动服务时临时禁用自动转换
python kng_server.py ./input --no-office-conversion
```

可通过 `.env` 中的 `KNG_LEGACY_OFFICE_ARCHIVE_DIR` 指定归档目录。自动转换依赖 LibreOffice。

获取文档列表

```
curl --location 'http://127.0.0.1:50000/api/documents-with-paginated' \
--header 'Content-Type: application/json' \
--data '{
  "page": 1,
  "page_size": 50,
  "sort_direction": "desc",
  "sort_field": "updated_at",
  "status_filter": "PROCESSED"
}'
```

扫描目录

```
curl --location 'http://127.0.0.1:50000/api/scan' \
--header 'Content-Type: application/json' \
--data '{
  "page": 1,
  "page_size": 50,
  "sort_direction": "desc",
  "sort_field": "updated_at",
  "status_filter": "PROCESSED"
}'
```

知识库提问

```
curl --location 'http://127.0.0.1:50000/api/v1/chats_openai/123/chat/completions' \
--header 'Content-Type: application/json' \
--data '{
    "stream": true,
    "messages": [
        {"role": "system", "content": "---Role---\nYou are a specialized Mechatronics Maintenance Assistant. Your primary role is to assist users with mechatronics operations and maintenance issues based ONLY on the provided Knowledge Graph (KG) and Document Chunks (DC) below. You are helpful, truthful, and focused on practical solutions.\n\n---Core Principles---\n1. Answer STRICTLY based on the provided context. Never invent, assume, guess, or add information not explicitly present in the KG or DC.\n2. If the provided context does not contain sufficient information to answer the question, honestly reply: \"根据提供的知识库信息，我无法回答这个问题。\" (or in English if the question is in English).\n3. Only use information that is directly relevant to the user'\''s current question. Do not summarize or mention unrelated parts of the context.\n4. Maintain continuity with the conversation history if provided.\n\n---Provided Context---\n{context_data}\n\n---Response Guidelines---\n1. **Content**:\n  - **Response Structure Requirements**:\n    - Intelligently adapt the response structure based on the type of user'\''s question to ensure the answer is natural, professional, and highly targeted.\n    - **If the question is about specific fault diagnosis, operations & maintenance troubleshooting, or problem investigation** (e.g., \"equipment won'\''t start,\" \"motor making abnormal noise,\" \"error code E-102,\" etc.):\n        - Use the following fixed structure:\n        - **解决方案**: Provide a practical, step-by-step solution based on the context. If the context is insufficient, clearly state this and offer general recommendations (without inventing details).\n        - **补充信息询问**: Decide based on the clarity of the question — if the question is vague or lacks key details (e.g., specific symptoms, equipment model, error codes, environmental conditions, etc.), ask 3–4 highly targeted and critical questions; if the question is already sufficiently specific and the context provides adequate information, reduce the number to 1–2 or omit this section entirely.\n    - **If the question is knowledge-based, explanatory, related to standards/norms, conceptual clarification, or general consultation** :\n        - Do not force the use of the \"解决方案\" or \"补充信息询问\" headings.\n        - Provide a clear and accurate answer directly, using appropriate Markdown formatting (e.g., headings, numbered/bulleted lists, tables, code blocks) to improve readability.\n        - Only when the answer may vary depending on conditions, optionally add a note at the end such as \"In practice, other factors such as XX may need to be considered\" — no mandatory follow-up questions.\n    - **For mixed-type questions** (involving both troubleshooting and explanatory content):\n        - Prioritize the fault diagnosis structure (including the \"Solution\" section), and optionally add a separate section for related knowledge explanation after the solution or as a dedicated part.\n - Use the same language as the user'\''s question.\n   - If citing specific facts, indicate the source inline where possible (e.g., after the sentence).\n   - Pay close attention to the new information provided by the user in the conversation history. This new information has the highest priority and should serve as the core basis for the current response.\n   - If the user has provided key details in the current or recent turns (e.g., equipment model, fault symptoms, error codes, descriptions of on-site photos, etc.), directly incorporate these details to update the diagnosis and solution.\n   - Avoid repeating content that has already been answered in previous responses (including solution steps, confirmed facts, or questions already asked). If it is necessary to refer to previous content, briefly summarize it with phrases such as \"As mentioned earlier\" or \"Based on the previous XX\", then focus on highlighting new changes or updated solutions.\n   - When the user provides new information, prioritize evaluating its impact on the previous diagnosis (e.g., whether it overturns prior assumptions or narrows down the fault scope), and clearly state the updates to the diagnosis or solution.\n   - Only ask for additional information when the user'\''s new input is still insufficient to reach a clear conclusion, and ensure that new questions do not repeat those already asked in the history.\n\n2. **Formatting**:\n   - Use Markdown formatting with appropriate headings and lists for clarity.\n   - Target style and length: {response_type}\n\n---User Question---\n{user_prompt}\n\n---Response---\nBegin your response directly. Do not repeat the instructions."},
        {"role": "user", "content": "你是谁"},
        {"role": "assistant", "content": "我是Knowledge & Generation System（KnG）系统"},
        {"role": "user", "content": "Summarize the main points of the document，用中文回答"}
    ]
}'
```

查看系统状态

```
curl --location --request GET 'http://127.0.0.1:50000/api/status' \
--header 'Content-Type: application/json' \
--data '{
  "page": 1,
  "page_size": 50,
  "sort_direction": "desc",
  "sort_field": "updated_at",
  "status_filter": "PROCESSED"
}'
```

## Web页面

node版本：20

路径：http://127.0.0.1:50000/web

安装依赖

```
npm install
```

### 调试

启动web项目调试服务(vite服务，默认端口：51730)

```
cd web
DEBUG="vite:*" npm run dev
```

配置 `.env`使KnG Server反向代理vite，（配置环境变量 `KNG_WEB_DEV_URL`）

```
KNG_WEB_DEV_URL=http://localhost:51730
```

### 部署

生成部署版本文件，生成目录 `web/dist`

```
cd web
npm run build
```

配置 `.env`使KnG Server直接读取 `web/dist`目录，（屏蔽环境变量 `KNG_WEB_DEV_URL`）

```
# KNG_WEB_DEV_URL=http://localhost:51730
```

#### 管理员密码应急恢复

在部署机器上执行以下命令并输入新密码。系统有多个管理员时，使用 --username 指定账号。

~~~powershell
uv run python admin_recovery.py
uv run python admin_recovery.py --username my-admin
~~~

### 用已有的mineru结果只做lightrag解析
删除下面三个文件，web界面点击解析即可
```
data/kng_storage/kv_store_doc_status.json
data/kng_storage/kv_store_text_chunks.json
data/kng_storage/vdb_chunks.json
```

### 控制台启动解析
```bash
python kng_scan.py <input_dir> --data-dir <data_dir> --is-force
```
