# Infrastructure

| Path | Purpose | Status |
|------|---------|--------|
| `../docker-compose.yml` | Local PostgreSQL and Redis with health checks and persistent volumes | Implemented (Milestone 0) |
| `docker/` | Dockerfiles for the API, worker, web app, and the restricted pipeline-execution sandbox image | Planned (Milestones 6 and 8) |
| `monitoring/` | Prometheus scrape configuration and Grafana dashboards | Planned (Milestone 7) |

Directories are created when their first real artifact is added; nothing here is a placeholder.
