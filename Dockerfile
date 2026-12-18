FROM python:3.12-slim
WORKDIR /app

RUN adduser --disabled-password --gecos "" myuser
USER myuser
ENV PATH="/home/myuser/.local/bin:$PATH"

# Install Python dependencies before copying app code so code edits reuse the dependency layer.
# requirements.txt references ./agents/running_coach/tp_mcp-*.whl relative to /app.
COPY --chown=myuser:myuser requirements.txt tp_mcp-*.whl /app/agents/running_coach/
RUN pip install --no-cache-dir -r /app/agents/running_coach/requirements.txt

COPY --chown=myuser:myuser . /app/agents/running_coach/
# ADK imports /app/agents/services.py before creating the session service: registers firestore://.
COPY --chown=myuser:myuser agents_dir_services.py /app/agents/services.py

EXPOSE 8080

# Note: in ADK 2.x --gemini_enterprise_app_name mounts /api/reasoning_engine and
# /api/stream_reasoning_engine required by Vertex AI Agent Runtime (it does not register with GE).
# --auto_create_session: a run for an unknown/expired (TTL-deleted) session id creates it instead of 404.
CMD exec adk api_server --port=8080 --host=0.0.0.0 \
    --session_service_uri="${SESSION_SERVICE_URI:?SESSION_SERVICE_URI must be set}" \
    --auto_create_session \
    --otel_to_cloud --gemini_enterprise_app_name=running_coach /app/agents

