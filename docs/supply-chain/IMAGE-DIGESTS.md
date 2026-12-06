# Runtime image digests

تم جلب هذه digests من Docker Hub Registry الرسمي (`registry-1.docker.io`) في 2026-12-06 UTC عبر Docker Registry API، مع طلب manifest index متعدد المنصات. لا توجد digest مخمّنة أو مستنتجة.

| الاستخدام | الوسم | digest | الملف |
|---|---|---|---|
| Backend base | `python:3.12-slim` | `sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016` | `backend/Dockerfile` |
| Local/CI PostgreSQL | `postgres:16-alpine` | `sha256:f2f98726820d0342055351c6e9d36e705f5bfffb3dd53ff556325114b08afb6d` | `backend/docker-compose.yml` |
| Local/CI Redis | `redis:7-alpine` | `sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe` | `backend/docker-compose.yml` |

## Update policy

The digest is a point-in-time supply-chain control, not a promise that the tag never changes. Refresh it deliberately, record the registry response and date, rerun image scanning, and review the resulting SBOM before changing the pin. GitHub Actions service images are controlled by the workflow's image tags and should receive the same explicit digest-pinning review in the next CI hardening pass.
