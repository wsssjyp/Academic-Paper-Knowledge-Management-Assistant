FROM debian:bookworm-slim
# Bootstrap HTTPS trust from the pinned Debian-based Python image. The minimal
# Debian image does not ship ca-certificates before its first apt invocation.
COPY --from=python:3.11-slim-bookworm /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
# All dependencies are installed at build time. Payloads cannot create sockets.
RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources \
    && apt-get -o Acquire::Retries=2 -o Acquire::https::Timeout=30 -o APT::Update::Error-Mode=any update \
    && apt-get -o Acquire::Retries=2 -o Acquire::https::Timeout=30 install -y --no-install-recommends \
    ca-certificates python3 python-is-python3 python3-seccomp python3-numpy python3-pandas python3-scipy python3-matplotlib \
    python3-openpyxl python3-pil python3-sklearn python3-statsmodels \
    python3-seaborn python3-fitz python3-docx \
    texlive-xetex texlive-lang-chinese texlive-latex-extra texlive-plain-generic \
    texlive-fonts-recommended texlive-fonts-extra texlive-bibtex-extra lmodern latexmk biber \
    fonts-noto-cjk fonts-noto-core \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -g 1000 researcher && useradd -u 1000 -g 1000 -M researcher \
    && mkdir -p /opt/paper /workspace/inputs /workspace/formal /workspace/candidate \
    && chmod 755 /opt/paper
COPY offline_runner.py /opt/paper/offline_runner.py
RUN chown root:root /opt/paper/offline_runner.py && chmod 444 /opt/paper/offline_runner.py
RUN kpsewhich biblatex.sty && kpsewhich gb7714-2015.bbx \
    && kpsewhich newtxtext.sty && kpsewhich binhex.tex && kpsewhich lmodern.sty && command -v biber
# OpenSandbox injects its control daemon. Payload uid/gid are forced by the adapter.
CMD ["tail", "-f", "/dev/null"]
