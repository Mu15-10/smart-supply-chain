# مدار الإمداد — Smart Supply Chain

منصة SaaS متعددة العملاء لإدارة سلسلة التوريد والتوزيع والمخازن. المشروع يستهدف شركات التوزيع والتجارة التي تحتاج إلى إدارة الموردين والمنتجات والمستودعات والمخزون وأوامر الشراء، مع واجهة عربية RTL، عزل قوي بين العملاء، وصلاحيات تشغيلية قابلة للتوسع.

> **الحالة الحالية:** الأساس البرمجي ووحدات العزل والصلاحيات وأمن الحسابات والبريد الإداري وplatform-admin lifecycle منفذة ومتحقق منها على PostgreSQL وRedis حقيقيين. 1-د-ج مقبولة نهائياً، و1-هـ قيد التنفيذ؛ لم يبدأ G1.

## ماذا يحتوي المستودع؟

| المسار | المحتوى |
|---|---|
| `backend/` | تطبيق FastAPI، نماذج SQLAlchemy، Alembic، PostgreSQL، Redis، Docker Compose واختبارات API والأمن. |
| `dashboard/` | لوحة React/Vite عربية RTL. الوضع الافتراضي Demo، مع إعدادات للربط بالـAPI الحقيقي. |
| `docs/` | العمارة، API، runbook، تقارير المراحل، ADRs، تدقيق Redis والعزل، وأدلة البناء. |
| `scripts/` | benchmark لكلمات المرور، تدقيق mutation لعزل العملاء، وprototype لـ PostgreSQL RLS. |
| `.github/workflows/ci.yml` | CI مقفل بالإصدارات/SHAs، يشغل PostgreSQL وRedis والفحوصات والاختبارات والبناء والتدقيق الأمني. |

التطبيق الحالي **Monolithic FastAPI** مع حدود منطقية داخلية؛ فصل الوحدات إلى modular monolith مؤجل عمداً إلى ما بعد بوابة القبول، حفاظاً على مسارات API وأشكال الاستجابات الحالية.

## المجال الوظيفي الحالي

- تسجيل الدخول، التسجيل المقيد، refresh tokens، logout وlogout-all.
- تحقق البريد واستعادة كلمة المرور عبر action tokens مخزنة كـhash فقط.
- إدارة المستخدمين والأدوار: `admin` و`purchasing` و`inventory` و`viewer`.
- الموردون، المنتجات، المستودعات، أرصدة المخزون وحركاته.
- أوامر الشراء والاستلام والموافقة وإعادة الطلب.
- idempotency دائمة للعمليات الحساسة.
- دعوات المستخدمين ودعوات إنشاء العملاء من خلال platform administrator.
- منصة إدارة منفصلة بـaudience/issuer/secret مستقلين وTOTP إلزامي.
- سجل تدقيق append-only محمي على مستوى PostgreSQL.
- outbox دائم للبريد مع retries وbackoff وdead-letter ومنع التكرار بين العمال.

## التشغيل المحلي السريع

### المتطلبات

- Python 3.12
- `uv` لتثبيت بيئة Python من `backend/uv.lock`
- Node.js وnpm للوحة التحكم
- Docker وDocker Compose للتشغيل الكامل، أو PostgreSQL وRedis حقيقيان للاختبارات

### Backend عبر Docker Compose

```bash
cd backend
cp .env.example .env
# غيّر كل CHANGE_ME، خصوصاً كلمات مرور PostgreSQL/Redis وJWT_SECRET
# راجع القيم قبل أي تشغيل مشترك

docker compose config
docker compose up --build
```

الخدمات المنشورة محلياً على loopback فقط:

- Auth/API: `http://localhost:8001`
- Supplier: `http://localhost:8002`
- Inventory: `http://localhost:8003`
- Order: `http://localhost:8004`
- PostgreSQL: `127.0.0.1:5432`
- Redis: `127.0.0.1:6379`

الخدمات الأربع تشغّل حالياً نفس تطبيق FastAPI مع متغير `SERVICE` للتوافق التشغيلي؛ لا تُعامل كخدمات مستقلة ذات كود منفصل بعد.

### Backend باستخدام بيئة Python المقفلة

```bash
cd backend
uv sync --locked
uv run --locked alembic upgrade head
uv run --locked uvicorn app.main:app --reload --port 8000
```

للتشغيل المحلي السريع يمكن استخدام SQLite عند عدم ضبط `TEST_DATABASE_URL`، لكن دليل القبول الحقيقي يستخدم PostgreSQL وRedis. لا تعتبر اختبارات SQLite دليلاً على توافق الإنتاج.

### Dashboard

```bash
cd dashboard
npm ci
npm run dev
```

لإنشاء نسخة إنتاجية:

```bash
npm run build
npm run preview
```

الوضع الافتراضي Demo. للربط بالـAPI استخدم `VITE_API_MODE=live` واضبط عناوين Auth/Supplier/Inventory/Order وفق بيئة التشغيل. يجب أن يكون أصل الواجهة ضمن `ALLOWED_ORIGINS` في الـbackend، وأن يكون HTTPS في النشر العام.

## الإعدادات والأمان

انسخ `backend/.env.example` ولا تضع `.env` أو أي secret في Git. أهم الإعدادات:

- `DATABASE_URL`: PostgreSQL هو مصدر الحقيقة للمعاملات.
- `REDIS_URL`: limiter وrefresh/idempotency وحالة outbox المؤقتة.
- `JWT_SECRET`: مفتاح JWT قوي وفريد، بطول كافٍ.
- `ALLOWED_ORIGINS` و`ALLOWED_HOSTS`: أصول ومضيفون محددون صراحة.
- `ALLOW_PUBLIC_REGISTRATION=false` في الإنتاج؛ onboarding الإنتاج يكون بالدعوات.
- `RETURN_INVITATION_TOKEN=false` في الإنتاج؛ التوكن يخرج عبر البريد فقط.
- `TRUSTED_PROXY_CIDRS`: شبكات الـreverse proxy الموثوقة. لا تستخدم `TRUSTED_PROXY_COUNT`؛ وجوده يفشل الإقلاع.
- `DOCS_ENABLED`: يتحكم فعلياً في `/docs` و`/openapi.json`.
- إعدادات limiter وoutbox وemail quotas موثقة في `backend/.env.example` وSettings.

التطبيع الأمني لعناوين العميل يقرأ X-Forwarded-For من اليمين فقط، ويقبل العناوين الواقعة بعد أول proxy غير موثوق؛ العناصر الواقعة إلى يسار العنوان المختار لا تُحلل لأنها بيانات مهاجم محتملة. هناك سقف 64 عنصراً و8192 بايتاً، وتُسجل حالات fallback دون تسريب العنوان الخام. راجع [ADR-001](docs/adr/ADR-001-trusted-proxy-cidrs.md).

## ما تم إنجازه أمنياً

### العزل والصلاحيات

- policy مركزية حسب `(HTTP method, path)`، مع fail-closed لأي route بلا سياسة.
- مصفوفات مولدة للأدوار والعملاء، واختبارات HTTP فعلية لمسار invitation → accept → login → JWT → enforcement.
- BOLA موحد بـ404 للموارد العابرة للعملاء دون تسريب في body أو headers أو counts/cursors.
- منع mass assignment لحقول `tenant_id`, `roles`, `status`, `id`, `is_active`, `version`.
- tenant predicates داخل استعلامات الموارد، لا في فحص handler فقط.
- جرد Redis واختبار idempotency على `(tenant_id, route, key)`، بما في ذلك التزامن بين عميلين.
- RLS prototype على PostgreSQL فقط؛ لم يُطبق RLS على schema الإنتاج قبل موافقة مستقلة.

### الحسابات والجلسات

- Argon2id عبر `argon2-cffi` دون Passlib runtime، مع مسار توافق وترقية hashes القديمة بعد الدخول الناجح.
- semaphore يحد تجزئة كلمات المرور المتزامنة لتجنب استنزاف الموارد.
- `token_version` في JWT مع تحقق من مصدر PostgreSQL؛ تغيير كلمة المرور/الدور/التعطيل/logout-all يبطل الجلسات.
- refresh-family rotation وreuse detection، وlogout بتوكن قديم يلغي العائلة كاملة.
- limiter لكل IP ولكل account/IP، وlimiter موزع لفشل second-factor على مستوى platform admin.
- لا تُسجل التوكنات أو كلمات المرور أو الأسرار في audit.

### البريد وPlatform Admin

- `EmailSender` مجرد abstraction مع SMTP وcapturing/logging implementations.
- email verification وpassword recovery وinvitations بتوكنات أحادية الاستخدام مخزنة كـhash.
- anti-enumeration في طلب استعادة كلمة المرور.
- outbox intent لا يخزن raw tokens أو rendered bodies؛ العامل يولد التوكن وقت التسليم.
- retries/backoff/dead-letter وتصنيف أخطاء SMTP وclaims ذرية بين العمال.
- platform admin بحد ثقة منفصل، audience/issuer/secret منفصل، TOTP إلزامي، أسرار TOTP مشفرة، وrecovery codes مخزنة كـHMAC hashes.

### سجل التدقيق

ADR-003 معتمد. سجل التدقيق append-only على PostgreSQL عبر privileges وtriggers تمنع `UPDATE` و`DELETE` و`TRUNCATE`. التفاصيل تسمح بقائمة حقول محددة، وتستخدم `ip_prefix` و`ip_hash` و`request_id` بدلاً من البيانات الحساسة. أضيفت أحداث platform login وsecond-factor failures وlimiter trips.

## الاختبارات والتحقق

التحقق الأخير استخدم PostgreSQL وRedis حقيقيين، وليس SQLite فقط:

```text
[test-bootstrap] database dialect: postgresql
238 passed, 1 skipped, 4 xfailed
```

- `ruff check`: ناجح.
- `ruff format --check`: ناجح.
- `mypy`: ناجح.
- Alembic upgrade/downgrade/upgrade/check على PostgreSQL: ناجح.
- CI يشغل PostgreSQL وRedis، الاختبارات، migration round-trip، build، dependency audit، Semgrep وsecrets checks.
- الأربع `xfail(strict=True)` المؤجلة تخص سياسة كلمات المرور المتقدمة وتتطلب ADR وموافقة المدير، ولا تُعتبر إصلاحاً منفذاً.

آخر CI أخضر على آخر commit:

- [GitHub Actions run 47533487093](https://github.com/Mu15-10/smart-supply-chain/actions/runs/47533487093)
- Commit: `464297c`
- Branch: `hardening/phase-0`

## ما لم يكتمل بعد

1. قبول المدير الرسمي لوحدة 1-د-ب.
2. آلية bootstrap تشغيلية موثقة لإنشاء أول platform admin في الإنتاج.
3. endpoints لإدارة دورة حياة TOTP: enrollment وrotation وrevocation واستبدال recovery codes.
4. اختبار قبول مع مزود SMTP خارجي، DNS reputation، bounce handling وcredentials حقيقية؛ الموجود حالياً mock/capturing/SMTP configuration tests.
5. مراقبة متعددة العمال؛ counters المحلية وfallback metrics ليست ضمان Prometheus متعدد العمليات بعد.
6. benchmark متكرر تحت حمل staging قبل تغيير Argon2id أو pool defaults.
7. قرار وتطبيق PostgreSQL RLS على كل schema؛ الـprototype لا يساوي تفويض إنتاج.
8. فصل `main.py` إلى modular monolith، وهو ممنوع قبل القبول والبوابات المطلوبة.
9. المراحل اللاحقة الخاصة بالمراقبة، الاحتفاظ بسجل التدقيق، والتكاملات المحاسبية/ERP/الباركود/الطباعة/البريد الخارجي.
10. قرارات العملة والضرائب والتوطين يجب أن تصبح country packs بعد اعتماد قواعد الدول والمراجعة القانونية، بما في ذلك PDPL والاحتفاظ بالبيانات.

## التقارير التفصيلية

- [العمارة](docs/ARCHITECTURE.md)
- [API](docs/API.md)
- [Runbook](docs/RUNBOOK.md)
- [تقرير 1-د-أ](docs/PHASE-1D-A-REPORT.md)
- [تقرير 1-د-ب](docs/PHASE-1D-B-REPORT.md)
- [تقرير 1-د-ج](docs/PHASE-1D-C-REPORT.md)
- [تقرير 1-هـ](docs/PHASE-1E-REPORT.md)
- [تقرير 1-ج](docs/PHASE-1C-REPORT.md)
- [تقرير 0](docs/PHASE-0-REPORT.md)
- [الأمن](docs/SECURITY.md)
- [تغييرات الأمن](SECURITY-CHANGES.md)
- [ADR-001: Trusted Proxy](docs/adr/ADR-001-trusted-proxy-cidrs.md)
- [ADR-003: Append-only Audit Log](docs/adr/ADR-003-append-only-audit-log.md)
- [ADR-002: PostgreSQL RLS](docs/adr/ADR-002-postgresql-rls.md)
- [Threat Model](docs/THREAT-MODEL.md)
- [Supply-chain SBOM and image digests](docs/supply-chain/IMAGE-DIGESTS.md)
- [تدقيق Redis والعزل](docs/REDIS-TENANT-AUDIT.md)
- [تدقيق tenant predicates](docs/TENANT-MUTATION-AUDIT.md)

## النشر

المستودع عام، لكن هذا لا يعني أن النشر الإنتاجي جاهز تلقائياً. يعتمد runtime المعتمد على PostgreSQL وRedis فقط؛ الأحداث تخرج من PostgreSQL outbox، وأزيل MongoDB من التطبيق وCompose وdependency. قبل النشر يجب توفير إدارة secrets، HTTPS، origin lockdown، trusted proxy CIDRs، SMTP provider، backup/restore، logging/monitoring، وrunbook تشغيلي. لا تُنشئ image digests من التخمين؛ يجب تثبيتها بعد التحقق من registry الفعلي.

## الترخيص

المشروع يستخدم MIT License؛ راجع [LICENSE](LICENSE).
