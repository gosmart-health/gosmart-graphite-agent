# Docker Support & Release Guide

All Docker build files, compose definitions, and release scripts live in `./docker/`.

Target Docker Hub repository:
- `imanabu/gosmart-graphite-agent` (`docker push imanabu/gosmart-graphite-agent:<tagname>`)
- Target platforms: `linux/amd64`, `linux/arm64`

## Quick Start (Local Build & Run)

### 1. Build for your local architecture

**Windows 11 (PowerShell 7):**

```powershell
./docker/release.ps1 -Load
```

**Linux / macOS (Bash):**

```bash
./docker/release.sh --load
```

### 2. Run with Docker

```bash
docker run --rm -p 8087:8087 --env-file .env imanabu/gosmart-graphite-agent:0.1.0
```

Or using Docker Compose from the repository root:

```bash
docker compose -f docker/docker-compose.yaml up --build
```

Verify the service health endpoint:

```bash
curl http://127.0.0.1:8087/api/v1/health
```

> **Note:** When running in Docker and connecting to Neo4j, Ollama, or MCP servers on your host machine, use `host.docker.internal` (mapped via `extra_hosts` in `docker/docker-compose.yaml`), e.g., `GOSMART_AGENT_DB_CONNECTION_URI=bolt://host.docker.internal:7687`.

## Multi-Arch Build & Manual Release to Docker Hub

### Dry run (preview tags and `docker buildx` command)

```powershell
# PowerShell 7 (Windows 11)
./docker/release.ps1 -DryRun -Push -Latest
```

```bash
# Bash (Linux / macOS)
./docker/release.sh --dry-run --push --latest
```

### Multi-arch build only (verifies both `linux/amd64` and `linux/arm64` without pushing)

```powershell
# PowerShell 7 (Windows 11)
./docker/release.ps1
```

```bash
# Bash (Linux / macOS)
./docker/release.sh
```

### Publish to Docker Hub

Log in interactively (`docker login`) or set `DOCKERHUB_USERNAME` and `DOCKERHUB_TOKEN`, then run:

```powershell
# PowerShell 7 (Windows 11)
./docker/release.ps1 -Push -Latest
./docker/release.ps1 -Push -Tag 0.1.0 -Latest
```

```bash
# Bash (Linux / macOS)
./docker/release.sh --push --latest
./docker/release.sh --push --tag 0.1.0 --latest
```
