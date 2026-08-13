# Scholar Harbor

> 把研究问题，变成一套可选择的真实文献。

> **Alpha 预览版**：当前主要面向 Windows + Microsoft Edge + Zotero 用户。ACS、Nature 和 Wiley 下载路径已实测；APS、OUP 及其他出版社的通用 Edge 回退仍是实验功能。

Scholar Harbor 是一个在 Windows 本机运行的文献工作台。它把自然语言研究问题转换为英文检索策略，从 OpenAlex 获取真实文献，完成可解释排序，并在用户勾选后尝试取得合法可访问的 PDF，最终以本地链接附件加入 Zotero。

项目默认不要求安装 Zotero 插件、浏览器插件或额外服务。首次使用只需准备三个 API Key，之后可以双击启动。

## 功能

- 使用 DeepSeek 将中文研究问题转换为多组英文检索式。
- 从 OpenAlex 获取真实文献、DOI、摘要和开放获取位置。
- 按主题相关度、期刊质量代理和文章影响进行透明排序。
- 人工选择后，优先从开放仓储下载 PDF，再尝试校园网可访问的出版社地址。
- 严格检查 PDF 文件头、文档结构及题名/DOI，拒绝登录页等伪 PDF。
- 按 DOI 检查 Zotero，避免重复下载，并以本地链接附件入库。
- 对 ACS 使用项目自带的专用 Edge 下载流程，不要求额外安装扩展。

## 使用要求

- Windows 10 或 Windows 11
- Microsoft Edge
- Python 3.11 或更高版本
- Node.js 22.13 或更高版本
- Zotero 桌面版
- 获取订阅全文时，需要所在机构允许的校园网或机构 VPN

## 获取三个 API Key

| 配置项 | 官方入口 | 用途 |
| --- | --- | --- |
| `OPENALEX_API_KEY` | [OpenAlex API 设置](https://openalex.org/settings/api) | 检索真实文献和来源指标 |
| `DEEPSEEK_API_KEY` | [DeepSeek API Keys](https://platform.deepseek.com/api_keys) | 理解研究问题和可选 AI 精排 |
| `ZOTERO_API_KEY` | [Zotero API Keys](https://www.zotero.org/settings/keys/new) | 创建条目和链接本地 PDF |

创建 Zotero Key 时，仅需为 **Personal Library** 授予读写权限。`ZOTERO_LIBRARY_ID` 通常留空，程序会通过 Key 自动解析数字 User ID。

API Key 只保存在本机 `.env` 文件中，该文件已被 Git 忽略。不要把 `.env`、日志或截图中的密钥提交到 GitHub。

## 安装

打开 PowerShell，克隆仓库并进入项目目录：

```powershell
git clone https://github.com/xiangjie208-art/scholar-harbor.git
cd scholar-harbor
```

然后运行：

```powershell
.\setup.ps1
```

安装脚本会创建 Python 虚拟环境、安装前后端依赖、构建网页，并在首次运行时从 `.env.example` 创建 `.env`。

随后打开 `.env`，填写三项配置：

```dotenv
OPENALEX_API_KEY=你的_OpenAlex_Key
DEEPSEEK_API_KEY=你的_DeepSeek_Key
ZOTERO_API_KEY=你的_Zotero_Key
```

其他配置均有默认值。新安装默认把 PDF 保存到当前用户目录下的 `ScholarHarbor_PDFs`；需要修改时再设置：

```dotenv
ZOTERO_PDF_DIRECTORY=D:\Zotero_PDFs
EDGE_DOWNLOAD_DIRECTORY=D:\Zotero_PDFs\_incoming
```

`CONTACT_EMAIL` 完全可选。填写后仅作为 Unpaywall 等开放获取服务的合理使用标识；留空不会影响核心检索和 OpenAlex 已提供的开放全文。

## 启动和停止

双击：

```text
启动 Scholar Harbor.cmd
```

后台服务就绪后会自动打开 `http://localhost:3000`。第二次启动会直接打开已有服务，不会重复运行。

停止时双击：

```text
停止 Scholar Harbor.cmd
```

也可以在 PowerShell 中运行 `./start.ps1` 和 `./stop.ps1`。

## Zotero

请保持 Zotero 桌面版运行，并在 Zotero 中启用：

```text
设置 → 高级 → 允许此计算机上的其他应用程序与 Zotero 通信
```

程序优先使用 Zotero 本机接口快速检查 DOI，无法连接本机接口时自动回退到 Zotero Web API。这个优化不增加配置步骤。

PDF 使用 `linked_file` 方式连接到 Zotero，不上传 Zotero Storage。请自行备份 `ZOTERO_PDF_DIRECTORY`。

## 全文获取策略

处理顺序如下：

1. 检查 Zotero 是否已有同 DOI 的 PDF。
2. 立即尝试 OpenAlex 已提供的开放 PDF。
3. 并行查询 Unpaywall、Crossref 和出版社候选地址。
4. 校验文件确实为目标论文 PDF。
5. ACS 文献使用项目内置的专用 Edge 配置与本地扩展。
6. 其他出版社的常规请求全部失败后，将最可能的 PDF 地址交给校园网直连 Edge，自动保存、校验并关闭专用窗口。

Wiley、APS、OUP、Elsevier 等非 ACS 出版社的常规请求默认显式继承 Windows 系统代理。若规则代理出口触发 403 或反自动化策略，程序会在常规来源全部失败后尝试启动校园网直连的专用 Edge，依次访问最可能的 PDF 地址。Wiley 回退已实测；其他出版社尚属实验支持，可能无法从文章落地页自动进入 PDF。这不需要新增 API 或浏览器插件，也不会修改系统代理设置。校园网或机构 VPN 能否访问某篇订阅全文，仍取决于所在机构的订阅范围、代理规则和出版社访问策略。

ACS 首次使用时可能出现机构登录页面。完成合法机构认证后，专用 Edge 配置会保留会话；下载结束后项目只关闭这次专用窗口。若学校提供固定 ACS 单点登录入口，可选填 `ACS_INSTITUTION_SSO_URL`。

## 排序说明

- 期刊论文：主题相关度 55% + 期刊质量代理 35% + 文章影响 10%。
- 期刊质量代理使用 OpenAlex 的 2 年平均被引与 h-index 在当前候选集中的百分位，不是 Clarivate Journal Impact Factor。
- 文章影响使用按发表年限归一化的被引表现。
- 会议论文、预印本和学位论文采用更重视主题相关度的权重。
- 排序不按出版社名称加分或减分。

## 常见问题

**下载到的是 HTML，不是 PDF**

项目会检查 `%PDF-` 文件头和 PDF 结构，HTML 登录页不会被链接到 Zotero。界面会显示该候选地址失败，并继续尝试其他来源。

**出版社返回 HTTP 403**

先确认浏览器在当前校园网/VPN 下可以访问该论文。项目会先尝试开放版本和 Windows 规则代理；全部失败时，再自动用校园网直连 Edge 下载。如果 Edge 也失败，再检查机构订阅、VPN 模式和出版社是否要求验证码。

**Zotero 中已经有论文，但项目仍准备下载**

确认 Zotero 正在运行且允许本机通信。项目会对 Local API 返回结果做 DOI 精确比对，并在本机接口不可用时查询 Web API。

**启动后没有自动打开网页**

查看 `data/api.err.log` 和 `data/web.err.log`。确认 3000 与 8765 端口未被其他程序占用，并重新运行 `setup.ps1`。

## 开发

GitHub Actions 会在每次 push 和 pull request 时自动运行后端测试、前端 lint、构建和渲染测试。

后端测试：

```powershell
.\.venv\Scripts\python.exe -m pytest
```

前端构建与测试：

```powershell
npm test
```

前端代码修改后执行 `npm run build`。普通启动会复用已有构建产物，只有产物不存在时才自动构建。

## 安全与使用边界

- 只下载用户明确勾选的论文，单个队列最多 25 篇。
- 出版社全文保持单并发和请求间隔。
- 不读取账号密码，不绕过验证码、登录或访问控制。
- 不把 API Key、浏览器配置、数据库或下载文件提交到仓库。
- 使用者应遵守所在机构的电子资源许可和出版社合理使用规则。
