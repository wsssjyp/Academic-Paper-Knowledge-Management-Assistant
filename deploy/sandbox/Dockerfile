FROM debian:bookworm-slim
# All dependencies are installed at build time. Payloads cannot create sockets.
RUN apt-get update && apt-get install -y --no-install-recommends \
    python3 python-is-python3 python3-seccomp python3-numpy python3-pandas python3-scipy python3-matplotlib \
    python3-openpyxl python3-pil python3-sklearn python3-statsmodels \
    python3-seaborn python3-fitz python3-docx \
    texlive-xetex texlive-lang-chinese texlive-latex-extra latexmk biber \
    fonts-noto-cjk fonts-noto-core \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -g 1000 researcher && useradd -u 1000 -g 1000 -M researcher \
    && mkdir -p /opt/paper /workspace/inputs /workspace/formal /workspace/candidate \
    && chmod 755 /opt/paper
COPY offline_runner.py /opt/paper/offline_runner.py
RUN chown root:root /opt/paper/offline_runner.py && chmod 444 /opt/paper/offline_runner.py
# OpenSandbox injects its control daemon. Payload uid/gid are forced by the adapter.
CMD ["tail", "-f", "/dev/null"]
