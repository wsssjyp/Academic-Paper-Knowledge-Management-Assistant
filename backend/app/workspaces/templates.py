"""Replaceable starter template; public 2016 rules are not school acceptance.

Reference: https://gschool.ecust.edu.cn/_t499/2016/1207/c8276a58972/page.psp
Checked 2026-10-12. The applicable current school template is still required.
"""
TEMPLATE_VERSION = "ecust-public-2016-draft-v1"
TEMPLATE_FILES = {
    "main.tex": r"""\documentclass[UTF8,zihao=-4,twoside,openany,fontset=fandol]{ctexbook}
\input{format.tex}
\begin{document}
\begin{titlepage}
\centering
{\zihao{4}\bfseries 华东理工大学硕士学位论文（格式草案）\par}
\vspace{2cm}
{\zihao{4}\bfseries [待补充：论文题目]\par}
\vspace{2cm}
[待补充：作者、专业、导师、提交日期]
\vfill
本稿采用可分发替代字体；学校封面、扉页及声明样张待核对。
\end{titlepage}
\frontmatter
\chapter*{作者声明}
[待补充：学校适用声明样张和本人签名]
\chapter*{摘要}
[待补充：依据已完成研究撰写中文摘要]
\par\noindent\textbf{关键词：}[待补充：三至五个关键词]
\chapter*{Abstract}
[TODO: verified English title, abstract and keywords]
\tableofcontents
\mainmatter
\input{chapters/introduction.tex}
\chapter{结论}
[待补充：由正文与数据支持的结论]
\backmatter
\bibliographystyle{unsrt}
\bibliography{references}
\chapter*{致谢}
[待补充：真实致谢内容]
\end{document}
""",
    "format.tex": r"""% Provisional public-rule layer; user-provided template takes precedence.
\usepackage[a4paper,top=28mm,bottom=20mm,left=25mm,right=25mm,headsep=8mm,footskip=12mm]{geometry}
\usepackage{setspace}
\setstretch{1.25}
\usepackage{graphicx,booktabs,amsmath,fancyhdr}
\usepackage[super,square,sort&compress]{natbib}
\pagestyle{fancy}
\fancyhf{}
\fancyhead[LO,RE]{\kaishu 华东理工大学硕士学位论文}
\fancyhead[LE,RO]{第\thepage 页}
\ctexset{chapter={format=\centering\heiti\zihao{4}},section={format=\songti\bfseries\zihao{-4}},subsection={format=\songti\zihao{-4}}}
% Figure/table/equation numbers are chapter-scoped in ctexbook.
% Chinese/English bilingual captions are authored in each candidate section.
""",
    "chapters/introduction.tex": r"""\chapter{引言}
\section{研究背景}
[待补充：研究背景、可追溯文献及具体页码或文本位置]
\section{研究目标}
[待补充：研究问题、方法和实验计划]
""",
    "references.bib": "% Add only verified bibliographic sources registered in this project.\n",
    "template-notes.md": "# 学校格式草案\n\n依据学校2016年公开页面建立可替换排版层。字体使用可分发替代字体；封面、扉页、声明、英文标准字体和当前适用规则等待实际模板核对。编译成功不代表学校格式验收通过。\n",
}
