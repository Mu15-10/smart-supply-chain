# مدار الإمداد — Threat Model (1-هـ)

## النطاق والقرار المعماري

النطاق هو الـFastAPI modular monolith، PostgreSQL، Redis، PostgreSQL outbox، SMTP provider، dashboard، Docker runtime، وCI supply chain. أزيل MongoDB من runtime في 1-هـ لأن التطبيق لا يحتاجه بعد تحويل event publication إلى PostgreSQL outbox وحده. لا يشمل هذا النموذج مزوداً خارجياً محدداً أو تكامل ERP/المحاسبة غير الموجود بعد.

**الأصول الحساسة:** كلمات المرور، مفاتيح JWT وplatform JWT، مفتاح تشفير TOTP، recovery-code hashes، action-token hashes، بيانات العملاء والمخزون وأوامر الشراء، audit log، outbox payloads، Redis limiter/idempotency state، CI credentials، وصور الحاويات والـdependency artifacts.

**الحدود:** المستخدم/المتصفح غير موثوق؛ reverse proxy موثوق فقط إذا كان peer ضمن `TRUSTED_PROXY_CIDRS`؛ التطبيق يصل إلى PostgreSQL وRedis عبر credentials منفصلة؛ migration/DB owner حدود إدارية منفصلة عن application role؛ SMTP طرف ثالث غير موثوق من ناحية التوافر والخصوصية؛ registry وGitHub Actions سلسلة توريد خارجية.

## المهاجمون والافتراضات

| الممثل | القدرة | الهدف المحتمل |
|---|---|---|
| مستخدم tenant خبيث | JWT صحيح لعميل واحد، طلبات HTTP عشوائية | BOLA، قراءة/تعديل بيانات عميل آخر |
| مهاجم غير موثق | الشبكة العامة، headers وXFF وbody تحت سيطرته | credential stuffing، enumeration، limiter bypass، SSRF/حقن |
| مستخدم platform مخترق | platform credential أو TOTP/recovery | إنشاء عملاء، تعطيل admins، تجاوز حدود tenant |
| عامل/عملية داخلية مخطئة | اتصال DB أو Redis صحيح لكن code path خاطئ | فقدان العزل أو تلف audit/outbox |
| مهاجم supply-chain | dependency/image/CI artifact ملوث | تنفيذ كود أو تسريب أسرار أثناء build/runtime |
| مزود SMTP أو شبكة خارجية مخترقة | metadata/messages أثناء التسليم | كشف دعوات أو action links وتعطيل التسليم |

## مسارات التهديد والضوابط

| التهديد | النتيجة | الضوابط الحالية | الدليل/الفجوة المتبقية |
|---|---|---|---|
| حذف tenant predicate أو BOLA في query | قراءة/تعديل بيانات عميل آخر | policy مركزية، predicates داخل SQL، 404 موحد، manifest وmutation | mutation يغطي المعروف؛ RLS مؤجل كdefense-in-depth في ADR-002 |
| mass assignment لـ`tenant_id`/roles/status | رفع صلاحيات أو نقل مورد | Pydantic allowlists واختبارات HTTP مولدة | route جديد يجب أن يضيف golden/BOLA/mass-assignment |
| XFF مزيف | تجاوز IP limiter أو audit attribution | trusted CIDRs، parsing من اليمين، limits/fallback metrics | origin lockdown واختبار خارجي قبل go-live |
| سرقة/إعادة استخدام token | دخول أو replay | hashes في DB/outbox، expiry، rotation/reuse detection، token_version | external provider acceptance لم يُنفذ |
| credential stuffing/TOTP guessing | account takeover أو lockout | Redis limiters، second-factor limiter، audit aggregation، break-glass خارج HTTP | counters process-local ليست Prometheus متعددة العمال |
| DB owner/app-role الخلط | تعديل audit أو تجاوز RLS | append-only trigger، role proof CI، ADR-002 role non-owner/NOBYPASSRLS | production role provisioning/runbook مطلوب |
| connection-pool tenant leakage | cross-tenant read/write | لا يوجد RLS production حالياً؛ app predicates | قبل RLS يجب اختبار `SET LOCAL` مع pool والworkers |
| Redis outage أو key collision | limiter/idempotency bypass أو denial | tenant-scoped keys، fail-closed حيث يلزم، TTL atomic، DB uniqueness | availability/SLA وRedis ACL/HA تشغيلية |
| outbox/SMTP failure | فقد أو تسريب دعوة/verification | transactional outbox، retries/backoff/lease/dead-letter، TLS verify | provider, bounce, DNS وsecret rotation خارج sandbox |
| dependency/image compromise | code execution أو data theft | uv.lock hashes، SBOMs، pinned image digests، pip/npm audit، Semgrep, gitleaks | image scan/promotion policy وsignature verification لاحقة |
| secrets في logs/CI/artifacts | takeover | no raw tokens/secrets in audit/logs، getpass bootstrap، CI secret scan | secret manager production وrotation runbook مطلوب |
| destructive DB event أو corruption | availability/integrity loss | migrations، backups requirement، append-only audit | restore drill وRPO/RTO لم يُثبتا في هذه المرحلة |

## أضواء حمراء للـGo-Live

1. يجب منع الوصول المباشر إلى origin واختبار XFF مزيف من خارج شبكة الـproxy.
2. يجب تشغيل التطبيق بدور PostgreSQL غير مالك، مع منع `BYPASSRLS` إذا فُعّل RLS لاحقاً، وفصل دور migrations.
3. يجب توفير secret manager، rotation، backup encryption، restore drill، وRPO/RTO مكتوبة.
4. يجب تثبيت artifact promotion على SBOM/digest، وفحص vulnerabilities عند كل تغيير، وعدم الثقة في tag متحرك.
5. يجب ضبط SMTP provider حقيقي مع TLS verification، bounce handling، وقياس تسليم دون وضع tokens في logs.
6. يجب تعريف retention وaccess review لسجل التدقيق وoutbox، مع تنبيه على fallback/rate-limit anomalies.

## قرارات خارج النطاق

- لا يُطبّق RLS على جداول الإنتاج في 1-هـ؛ القرار المرحلي في [ADR-002](adr/ADR-002-postgresql-rls.md).
- لا يعود MongoDB بديلاً للأحداث. إذا احتجنا read model أو search لاحقاً، يلزم ADR جديد وتهديدات/نسخ/retention منفصلة.
- لا يبدأ G1 قبل قبول هذا التقرير ومراجعة عناصر go-live المتبقية.
