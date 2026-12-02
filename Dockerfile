ARG MAIBOT_IMAGE
FROM ${MAIBOT_IMAGE}
USER root
RUN apt-get update && apt-get install -y --no-install-recommends nodejs npm chromium fonts-noto-cjk git && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/maibot-yunzai
COPY requirements.txt ./
RUN --mount=type=cache,target=/root/.cache/uv uv pip install --python /MaiMBot/.venv/bin/python -r requirements.txt
COPY engine/package*.json ./engine/
RUN --mount=type=cache,target=/root/.npm npm ci --prefix engine --omit=dev --ignore-scripts
COPY . .
RUN if [ -f engine/miao-source.zip ]; then /MaiMBot/.venv/bin/python engine/build.py --archive engine/miao-source.zip; else /MaiMBot/.venv/bin/python engine/build.py; fi
RUN mkdir -p /MaiMBot/plugins && ln -s /opt/maibot-yunzai /MaiMBot/plugins/tiki.yunzai
ENV YUNZAI_CHROMIUM=/usr/bin/chromium
WORKDIR /MaiMBot
