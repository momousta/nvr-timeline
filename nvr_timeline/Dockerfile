FROM python:3.12-alpine3.24

ARG BUILD_ARCH=amd64
ARG BUILD_VERSION=dev
ENV NT_VERSION=${BUILD_VERSION}

RUN apk upgrade --no-cache && apk add --no-cache font-dejavu tzdata && pip install --no-cache-dir --upgrade pip
COPY requirements.txt /opt/nvr_timeline/requirements.txt
RUN pip install --no-cache-dir -r /opt/nvr_timeline/requirements.txt

# go2rtc (MIT): this version and no other, as its makers published it.
RUN set -e; case "$BUILD_ARCH" in \
      amd64) a=amd64; sum=1929e3f41bbb9dae76e0180a25271f019c66e291aef316e225fd044fbb51686c ;; \
      aarch64) a=arm64; sum=876cb62cd9140e8bb21db02b4539d44aed5b565bc24996cb94f8b9e87ea035f0 ;; \
      *) echo "no go2rtc for $BUILD_ARCH"; exit 1 ;; esac; \
    wget -qO /usr/local/bin/go2rtc "https://github.com/AlexxIT/go2rtc/releases/download/v1.11.0/go2rtc_linux_$a"; \
    echo "$sum  /usr/local/bin/go2rtc" | sha256sum -c -; chmod 755 /usr/local/bin/go2rtc

COPY LICENSE THIRD_PARTY.md /usr/share/licenses/nvr_timeline/
COPY app /app
# It can't write to its own program (apparmor.txt), so Python's compiled copies are made here.
RUN python -m compileall -q /app
# The way to Home Assistant, which starts the app itself.
CMD ["python", "-u", "/app/door.py"]
