# Development / runtime image for the Python backend.
# Source code is bind-mounted by compose.yaml, so the image holds only dependencies.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY requirements.txt requirements-dev.txt constraints.txt ./
RUN pip install --root-user-action=ignore -r requirements-dev.txt -c constraints.txt

# Run as an unprivileged user (uid overridden by compose to match the host).
RUN useradd --create-home --uid 1000 app
USER app

CMD ["python", "-m", "pytest", "-q"]
