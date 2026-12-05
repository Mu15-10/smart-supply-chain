# Backend — مدار الإمداد

Backend المشروع هو تطبيق FastAPI واحد يعمل كنواة modular monolith قيد التطوير. يحتوي على حدود Auth وSupplier وInventory وOrder وPlatform Admin، ويستخدم PostgreSQL للبيانات المعاملية، Redis للحالة المؤقتة والـlimits/idempotency، وMongoDB للأحداث الحالية. الحفاظ على مسارات API وأشكال الاستجابات هو شرط أساسي أثناء refactoring.

## المتطلبات

- Python 3.12
- `uv`
- PostgreSQL 16 أو أحدث متوافق
- Redis 7 أو أحدث
- MongoDB 7 عند تشغيل المسار الذي يستخدم الأحداث
- Docker Compose اختياري للتشغيل المحلي الكامل

## تثبيت مقفل وقابل لإعادة الإنتاج

```bash
cd backend
uv sync --locked
```

لا تستخدم `pip install` عشوائياً في CI؛ `uv.lock` يحتوي hashes ويُستخدم في Docker وGitHub Actions عبر `uv sync --locked`.

## الإعداد

```bash
cp .env.example .env
```

غيّر كل قيم `CHANGE_ME`، خصوصاً:

- `POSTGRES_PASSWORD`, `DATABASE_URL`
- `MONGO_PASSWORD`, `MONGO_URL`
- `REDIS_PASSWORD`, `REDIS_URL`
- `JWT_SECRET`
- `ALLOWED_ORIGINS`, `ALLOWED_HOSTS`

في الإنتاج استخدم `ENVIRONMENT=production` و`ALLOW_PUBLIC_REGISTRATION=false` و`RETURN_INVITATION_TOKEN=false`. لا تستخدم `TRUSTED_PROXY_COUNT`; الإعداد أزيل من المنطق ووجوده يفشل الإقلاع. استخدم `TRUSTED_PROXY_CIDRS` فقط عند معرفة شبكات الـproxy المتصلة مباشرة بالتطبيق.

## التشغيل عبر Compose

```bash
docker compose config
docker compose up --build
```

Compose يشغل PostgreSQL وMongoDB وRedis وخدمة migration وأربع نسخ تشغيلية من نفس تطبيق FastAPI:

| الخدمة | المنفذ المحلي |
|---|---:|
| `auth` | `8001` |
| `supplier` | `8002` |
| `inventory` | `8003` |
| `order` | `8004` |
| PostgreSQL | `5432` |
| MongoDB | `27017` |
| Redis | `6379` |

المنافذ مربوطة على `127.0.0.1`. migration تشغل `alembic upgrade head` قبل الخدمات. لا تعرض قواعد البيانات مباشرة على الإنترنت.

## التشغيل اليدوي

```bash
uv run --locked alembic upgrade head
uv run --locked uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

فحوص الصحة:

```bash
curl -f http://127.0.0.1:8000/health/live
curl -f http://127.0.0.1:8000/health/ready
```

`/metrics` غير عام حالياً ويعيد `404` افتراضياً. العدادات process-local وليست مراقبة موثوقة مع عدة workers إلى أن تُنفذ بنية Prometheus multiprocess في مرحلة المراقبة.

## المسارات الوظيفية

- `/auth/*`: التسجيل، الدخول، refresh، logout، logout-all، تغيير كلمة المرور، التحقق بالبريد، recovery، invitations.
- `/users/*`: إدارة مستخدمي العميل والصلاحيات وفق policy مركزية.
- `/suppliers/*`, `/inventory/*`, `/purchase-orders/*`: الموارد التشغيلية مع tenant predicates وBOLA tests.
- `/platform/*`: platform administrator وtenant invitations وTOTP.
- `/health/*`: health endpoints عامة ضمن whitelist صريحة.

راجع `docs/API.md` وOpenAPI عند تفعيل `DOCS_ENABLED` في بيئة تطوير فقط.

## قواعد الأمان الأساسية

1. كل استعلام مورد tenant يجب أن يثبت `tenant_id` داخل الاستعلام نفسه.
2. كل route جديد يحتاج policy، golden entry، BOLA، mass-assignment، واختبار mutation للـpredicate الجديد.
3. مفاتيح idempotency تستخدم `(tenant_id, route, key)` مع unique constraint.
4. التوكنات الخام لا تُخزن في DB أو outbox؛ يُخزن hash فقط ويُولد التوكن عند التسليم.
5. audit log append-only محمي بـPostgreSQL privileges/triggers.
6. مفاتيح Redis التي تحتاج tenant تتضمن tenant scope؛ المفاتيح العامة موثقة في جرد Redis.
7. email/token/password/secret لا تدخل تفاصيل audit الخام.

## قاعدة البيانات وAlembic

```bash
uv run --locked alembic upgrade head
uv run --locked alembic downgrade -1
uv run --locked alembic upgrade head
uv run --locked alembic check
```

PostgreSQL هو مسار القبول. SQLite مسار محلي محدود فقط، ولا يثبت triggers/privileges الخاصة بـPostgreSQL.

## الاختبارات

إعداد قبول مشابه لـCI:

```bash
export TEST_DATABASE_URL='postgresql+psycopg://supply_ci:supply_ci@127.0.0.1:5432/supply_ci'
export DATABASE_URL="$TEST_DATABASE_URL"
export REDIS_URL='redis://127.0.0.1:6379/15'
export JWT_SECRET='CHANGE_ME_TEST_JWT_SECRET_12345678901234567890'
export ENVIRONMENT='test'

uv run --locked ruff check app tests scripts
uv run --locked ruff format --check app tests scripts
uv run --locked mypy app --ignore-missing-imports
uv run --locked pytest -s -q -rs
```

الاختبار يطبع dialect قاعدة البيانات في بداية الجلسة. آخر دليل موثق: `218 passed, 1 skipped, 4 xfailed` على PostgreSQL وRedis حقيقيين. الأربع xfails strict تخص سياسة كلمات المرور المتقدمة المؤجلة إلى ADR مستقل.

اختبارات السلوك الخارجي، مثل SMTP وRedis والساعة وtrusted proxy، تحتوي تعليقات توضح ما الذي تحاكيه ومصدر السلوك. اختبارات الثغرات صممت لتفشل قبل الإصلاح ثم تنجح بعده.

## CI

`.github/workflows/ci.yml` يشغل، حسب job، PostgreSQL وRedis services، تثبيت `uv.lock`، migration round-trip، الاختبارات، Ruff، format، mypy، build، `pip-audit`، `npm audit`، Semgrep مع `p/python` و`p/security-audit`، وفحص الأسرار. الإجراءات مثبتة على SHAs كما يتطلب مسار hardening.

آخر تشغيل أخضر:

[GitHub Actions run 47533487093](https://github.com/Mu15-10/smart-supply-chain/actions/runs/47533487093) على commit `464297c`.

## ما يزال ناقصاً

- bootstrap تشغيلي لأول platform admin.
- lifecycle endpoints لتسجيل/تدوير/إبطال TOTP وrecovery codes.
- قبول SMTP خارجي وDNS/bounce/provider credentials.
- Prometheus multiprocess monitoring وalerting.
- benchmark staging متكرر لـArgon2id وpool/outbox.
- قرار تطبيق RLS على schema الإنتاج؛ الـprototype موجود في `scripts/rls_prototype.sql` فقط.
- فصل التطبيق إلى modules، وهو مؤجل حتى القبول الرسمي.
- country packs للعملات والضرائب والlocale/timezone والتكاملات الخارجية.
