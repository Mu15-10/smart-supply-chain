# تقرير المرحلة 1-هـ — RLS وMongoDB وسلامة سلسلة التوريد

- **الحالة:** تنفيذ 1-هـ مكتمل محلياً؛ ينتظر مراجعة المدير.
- **النطاق:** قرار PostgreSQL RLS مع prototype محدود، إزالة MongoDB من runtime، SBOM، image digests، وthreat model.
- **G1:** لم يبدأ.
- **Commit التنفيذ:** `25bfd80d2a9eb9989137d3fd2d642ea8564ab94d`.
- **CI:** [Foundation CI run 47703618281](https://github.com/Mu15-10/smart-supply-chain/actions/runs/47703618281) — **success** على commit `25bfd80`.

## 1. قرار RLS

تم تنفيذ `scripts/rls_prototype.sql` على PostgreSQL الحقيقي `supply_ci`، باستخدام جدولين disposable فقط: `suppliers_probe` و`inventory_probe`، و10,000 صف لكل جدول، موزعة بالتساوي على tenant-a وtenant-b. الدور التطبيقي غير مالك و`NOSUPERUSER NOBYPASSRLS`، مع `FORCE ROW LEVEL SECURITY` و`SET LOCAL app.tenant_id` داخل transaction.

النتيجة:

```text
SET LOCAL app.tenant_id = 'tenant-a' -> suppliers_visible=5000, inventory_visible=5000
SET LOCAL app.tenant_id = 'tenant-b' -> suppliers_visible=5000, inventory_visible=5000
```

قياس smoke واحد بـ`EXPLAIN (ANALYZE, BUFFERS)`:

| الجدول | explicit predicate | RLS policy | الحكم |
|---|---:|---:|---|
| suppliers_probe | 3.116 ms | 2.463 ms | لا استنتاج أداء من تشغيل واحد |
| inventory_probe | 2.522 ms | 2.344 ms | لا استنتاج أداء من تشغيل واحد |

**القرار:** تأجيل التفعيل الشامل في schema الإنتاج. يبقى RLS مرشح defense-in-depth مرحلياً، لا بديلاً عن tenant predicates أو BOLA أو mutation guard. قبل أي rollout يجب اختبار pooling و`SET LOCAL`، missing context، الكتابة بـ`WITH CHECK`، workers، rollback، وp95/p99 تحت حمل.

الأدلة الخام محفوظة في [rls-prototype-postgres.txt](ops/rls-prototype-postgres.txt)، والقرار الكامل في [ADR-002](adr/ADR-002-postgresql-rls.md).

## 2. إزالة MongoDB

لم يعد التطبيق يستخدم MongoDB بعد الآن. كانت الأحداث تكتب إلى Mongo side-write اختيارية بجانب outbox؛ أزيل هذا المسار وأصبح PostgreSQL outbox هو مصدر الحدث الدائم، وهو متسق مع transactional commit/retry/dead-letter الموجود.

التغييرات:

- حذف `pymongo` من `pyproject.toml` و`uv.lock`.
- حذف Mongo imports/connection/event write من `backend/app/main.py`.
- حذف `mongo_url` من Settings وMongo variables من `.env.example`.
- حذف خدمة MongoDB وvolume وdepends_on من `docker-compose.yml`.
- تحديث README وrunbook-facing docs لتقول إن PostgreSQL وRedis هما runtime dependencies.
- أبقيت الإشارات التاريخية في `docs/archive` و`backend/reference` كتصميمات سابقة، وليست مكونات runtime؛ أي عودة لـread model تحتاج ADR جديداً.

## 3. SBOM والـdigests

تم توليد CycloneDX 1.5 من lockfiles:

- [Python SBOM](supply-chain/sbom-python.cdx.json): 37 components، مصدره `uv.lock` production dependencies.
- [Dashboard SBOM](supply-chain/sbom-dashboard.cdx.json): 52 components، مصدره `dashboard/package-lock.json` مع `--omit dev`.
- [Image digests](supply-chain/IMAGE-DIGESTS.md): digests جُلبت من Docker Hub Registry API الرسمي، وليست تخميناً.

تم تثبيت:

- `python:3.12-slim` في `backend/Dockerfile`.
- `postgres:16-alpine` و`redis:7-alpine` في Compose.

هذه pins هي نقطة زمنية ويجب إعادة فحصها عمداً مع إعادة توليد SBOM وفحص الصور عند التحديث.

## 4. Threat model

أُضيف [Threat Model](THREAT-MODEL.md) ويغطي الأصول، الممثلين، حدود الثقة، BOLA/mass assignment، XFF، tokens/TOTP، DB roles/RLS، Redis، outbox/SMTP، dependency/image supply chain، الأسرار، والنسخ الاحتياطي. كما يحدد red flags قبل Go-Live وحدود ما لم يُنفذ.

## 5. أسئلة الفشل الأربعة

| التغيير | عند الفشل | التوازي | انهيار العملية | المخزن في الراحة |
|---|---|---|---|---|
| إزالة Mongo | event يبقى في PostgreSQL outbox ضمن transaction | outbox claims تستخدم locks/leases | worker يعيد المحاولة من outbox | لا event side-write ثانية؛ payload في PostgreSQL وفق سياسة outbox |
| RLS prototype | policy fail-closed عند غياب tenant setting | transaction-local context لا يُشارك | rollback يعيد connection بدون context | policy وtenant IDs فقط؛ لا أسرار |
| SBOM/digest pin | build/verification يفشل بدلاً من قبول tag متغير | CI jobs مستقلة على نفس lock/artifact | لا artifact promotion جزئي | SBOM وhashes committed؛ لا credentials |

## 6. التحقق والقيود

تم تشغيل prototype على PostgreSQL حقيقي وتسجيل output. لم يتم تشغيل Docker build محلياً لأن Docker CLI غير متاح في sandbox؛ لذلك لم أدّعِ image scan أو runtime digest pull محلياً. تم التحقق من digests عبر registry API الرسمي. يجب أن يفحص CI الصور/registry عند pipeline.

بعد تنظيف ملكية `audit_log` التي غيّرها prototype مؤقتاً إلى الدور التجريبي، أُعيدت الملكية إلى `supply_ci` وأعيد full suite من بيئة نظيفة:

```text
[test-bootstrap] database dialect: postgresql
238 passed, 1 skipped, 4 xfailed, 1 warning in 77.30s
ruff check .              -> All checks passed
ruff format --check .     -> 42 files already formatted
mypy app --ignore-missing-imports -> Success: no issues found in 6 source files
compose yaml              -> valid
SBOM JSON                 -> CycloneDX 1.5; Python 37 components; dashboard 52 components
```

المحاولة السابقة التي أنتجت 136 فشلاً كانت بسبب صلاحيات البيئة المحلية التي تركها prototype (`audit_log` مملوكاً لدور RLS تجريبي)، وليست نتيجة code regression؛ تم توثيق السبب وتصحيحه قبل النتيجة النهائية أعلاه.

وأيضاً:

```text
alembic check             -> No new upgrade operations detected
pip-audit                 -> No known vulnerabilities found
npm audit --omit=dev      -> found 0 vulnerabilities
npm run build             -> success (Vite production build)
```

لم يبدأ G1، ولم تُطبق RLS على جداول الإنتاج، ولا توجد migration production لـRLS. يتوقف العمل هنا بعد هذا التقرير إلى أن يراجع المدير 1-هـ.
