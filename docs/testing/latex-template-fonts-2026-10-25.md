# LaTeX 模板字体支持（2026-10-25）

## 功能

- 写作工作台的项目文件/ZIP 导入支持 `.ttf`、`.ttc`、`.otf`（大小写扩展名均可），字体作为二进制资源保存，沿用哈希校验、不可变草稿、正式接受及源码 ZIP 导出。
- 保持单文件 50 MiB、总内容 100 MiB、最多 500 个项目文件，以及路径、符号链接、文件类型和覆盖确认限制。
- 导入时对 `.tex`、`.cls`、`.sty` 中常见 fontspec/xeCJK 命令的显式字体文件名进行大小写修正，并在确认窗口列出修正。
- 仅匹配当前导入包内唯一、目录一致的字体资源；不解释 TeX 宏、系统字体名、目录大小写差异或项目外路径，不修改注释命令。
- 沙箱镜像增加 `texlive-fonts-recommended`、`texlive-fonts-extra`、`texlive-bibtex-extra` 和 `lmodern`，供 `newtxtext`、`gb7714-2015`、Latin Modern 等模板依赖使用。沿用 XeLaTeX、Biber、禁用 shell escape 和运行时禁止下载依赖的边界。

## 用户提供的原始模板

`ecust_master_thesis.zip` 包含 6 个文件：`template.tex`、`bib_template.bib`、两张图片及 `SimSun/SIMSUN.TTC`、`KaiTi/SIMKAI.TTF`。

导入主文件选择 `template.tex`。字体引用自动由 `SimSun.ttc`、`SimKai.ttf` 修正为 `SIMSUN.TTC`、`SIMKAI.TTF`；字体和图片原始字节保持不变。用户原 ZIP 未修改，也未加入仓库。

## 验证证据

- 后端定向回归：`python -m pytest tests/test_latex_fonts.py tests/test_phase23_drafts.py tests/test_phase23_compilation.py -q`，40 passed。覆盖字体导入、确认、保存、正式接受参数、哈希资源读取、编译暂存和完整源码导出，以及原有导入安全边界。
- TypeScript：`node node_modules/typescript/bin/tsc --noEmit` 通过。
- Playwright：字体选择/修正提示、原有导入编辑接受流程 2 项通过（`phase23-draft.spec.ts -g 'template font|import, edit'`）。首次开发服务器就绪超时，单独启动服务器确认可访问后通过；使用模拟 API，不代表真实服务集成验收。
- 原 ZIP 使用内存数据库夹具执行真实预检查/导入确认：6 个文件、4 个二进制资源，逐一核对原字节通过，字体引用修正 2 处。该项不代表 PostgreSQL 验收。
- 使用原 ZIP 两个字体和修正后的原始字体命令，在临时 Docker 容器（`paper-assistant-sandbox:23`、无网络、只读输入）运行 XeLaTeX：宋体/楷体中文探针成功生成 1 页 PDF，退出码 0。临时容器及输入目录已清理。

## 部署与验证边界

现有镜像实查缺少 `newtxtext.sty`、`gb7714-2015.bbx` 和 `lmodern.sty`；必须重建沙箱镜像才能使用补充依赖，前后端也需要部署本次代码。字体探针通过不代表完整论文模板编译或学校格式验收通过。

本次未重建/部署应用或沙箱镜像，未修改应用数据，未完成真实应用队列、MCP、PostgreSQL、OpenSandbox 全链路验收。阶段状态保持不变。
