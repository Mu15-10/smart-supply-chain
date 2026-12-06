# تقرير المرحلة 1-د-ج — دورة حياة platform admin وTOTP

- **الحالة:** التنفيذ المحلي مكتمل؛ ينتظر مراجعة المدير وقبولها.
- **النطاق:** bootstrap لمرة واحدة، دورة حياة TOTP وrecovery codes، platform logout/token version، تفعيل وتعطيل administrator مع منع تعطيل آخر admin، تغيير كلمة المرور، break-glass CLI، اختبار SMTP بشهادة self-signed، وتثبيت dependency/lock.
- **Commit التنفيذ:** سيُثبت في سجل Git بعد اعتماد هذا التقرير.
- **CI:** التشغيل الأول على `bb06756` فشل في خطوة append-only بسبب استخدام الاختبار الخاصية القديمة `pgcode` مع psycopg3 (`RaiseException` يوفّر `sqlstate`). صُحح الاختبار إلى `sqlstate` وأعيد تشغيله محلياً بنجاح؛ رابط التشغيل الأخضر سيُضاف بعد دفع إصلاح الاختبار.

## ما تم تنفيذه

### 1. Bootstrap لمرة واحدة

أُضيف `python -m app.cli platform-admin bootstrap`. يقرأ كلمة المرور عبر `getpass` فقط، ويرفض التنفيذ إذا كان هناك أي platform admin، وينشئ TOTP عشوائياً وrecovery codes عشوائية. لا تمر كلمة المرور أو material عبر argv أو environment أو logs. بعد نجاح transaction فقط يطبع seed/otpauth URI وrecovery codes مرة واحدة على stdout؛ قاعدة البيانات تحفظ TOTP مشفراً بـFernet وrecovery codes كـHMAC-SHA256 hashes فقط، مع audit event.

يوجد اختبار لفشل التنفيذ قبل commit: لا تُطبع الأسرار ولا يُنشأ admin عند حقن فشل transaction. وتغطي الاختبارات عدم إمكانية bootstrap مرتين، وعدم وجود secret خام في DB أو logs.

### 2. دورة TOTP وrecovery

أُضيفت مسارات `enroll` و`rotate` و`revoke` واستبدال recovery codes. العمليات الحساسة تتطلب كلمة المرور الحالية مع عامل ثانٍ حالي؛ recovery code بديل فقط عندما لا يكون TOTP مفعلاً، وتُستهلك الأكواد تحت قفل صف. التدوير لا يعيد أسراراً قديمة، والاستبدال يبطل المجموعة القديمة كلها. `revoke` يجعل ciphertext قابلاً لـNULL عبر migration `010_totp_lifecycle` ويمنع الدخول العامل الثاني المطلوب.

كل route مضاف إلى policy المركزية وإلى golden table اليدوية، مع audit actions منفصلة واختبارات mass-assignment وlifecycle.

### 3. Logout، token version، وحالة administrator

`POST /platform/admin/logout` يرفع `token_version`، فتُبطل platform access tokens الحالية. تغيير كلمة المرور يرفع النسخة كذلك. مسار status يقفل صفوف جميع `PlatformAdmin` في PostgreSQL قبل عدّ الفعّالين، فلا يمكن تعطيل آخر admin فعّال. يوجد اختبار PostgreSQL متزامن يثبت بقاء admin فعّال واحد عند محاولتين متوازيتين، مع ترتيب step-up لتفادي deadlock.

### 4. Break-glass

أُضيفت أوامر CLI فقط لفك limiter أو reset TOTP، بلا endpoint:

```text
python -m app.cli platform-admin break-glass unlock-limiter --approval-file <file>
python -m app.cli platform-admin break-glass reset-totp --approval-file <file>
```

يتطلب كل أمر ملف موافقة خارجياً يحتوي العلامة `MADAR-BREAK-GLASS-APPROVED:`، ويسجل audit event مستقل. يوجد warning عند تفعيل second-factor limiter lock. يوضح runbook المقايضة: من يملك كلمة المرور يستطيع قفل العامل الثاني ضمن نافذة محدودة، لكن لا توجد واجهة HTTP عامة لتجاوز العامل.

### 5. SMTP وTLS

أُضيف `smtp_ca_file` إلى Settings، ويحمّل EmailSender CA مخصصاً مع إبقاء TLS verification مفعلاً افتراضياً. اختبار تكامل ينشئ خادماً محلياً بشهادة self-signed: الإرسال يفشل بلا CA وينجح عند تزويد CA. تم أيضاً التقاط `ssl.SSLError` المتوقع داخل handler الاختباري حتى لا يطبع handshake الفاشل stack trace مضللاً.

### 6. تدقيق append-only وdependency

حُدّث `test_phase1d_audit_role.py` ليتحقق من رسالة trigger وSQLSTATE `P0001` عند UPDATE/DELETE/TRUNCATE، ومن رفض دور INSERT-only بـ`42501` عند تزويد URL الدور. أُضيف إنشاء الدور ومنحه INSERT فقط إلى CI. بعد ظهور فشل CI الأول، صُححت قراءة SQLSTATE لتطابق psycopg3، ثم شُغّل الاختبار محلياً بإعداد الأدوار نفسه: `1 passed`. في التشغيل العام الكامل بدون URL الدور بقي الاختبار **skipped**؛ لا أعتبر ذلك دليلاً على نجاح role-proof.

استُبدلت dev dependency من `httpx` إلى `httpx2`، وأُعيد توليد `backend/uv.lock`.

## قاعدة الأسئلة الأربعة

| المجال | الفشل | التوازي | انهيار العملية | التخزين في الراحة |
|---|---|---|---|---|
| Bootstrap | transaction لا تطبع material ولا تترك admin جزئياً | رفض bootstrap الثاني وقفل/فحص DB | لا material قبل commit؛ لا admin جزئي | TOTP مشفر وrecovery HMAC فقط |
| TOTP/recovery | rollback/رد عام دون أسرار | row locks وTOTP replay step | rotation لا تنشر السر قبل commit؛ القديم لا يعاد | ciphertext أو hashes، لا plaintext |
| Status/logout/password | رفض آخر admin أو rollback | lock صفوف admins وtoken version ذري | لا تغيير جزئي بعد rollback | token_version/password hash فقط |
| Break-glass/limiter | approval خارجي مطلوب وaudit | limiter موزع عبر Redis | CLI لا يغير DB قبل commit | لا approval material في DB؛ audit metadata فقط |
| SMTP | TLS verification يفشل بلا CA | EmailSender مستقل لكل إرسال | exception لا يقتل worker | لا secrets/tokens في message logs |

## أدلة الاختبار المحلي

البيئة المستخدمة: PostgreSQL وRedis حقيقيان، مع `uv sync --locked` و`uv run --locked`، وظهر dialect صراحة في pytest.

```text
[test-bootstrap] database dialect: postgresql
238 passed, 1 skipped, 4 xfailed, 1 warning in 119.18s
```

الاختبار المستهدف بعد تهذيب SMTP handler:

```text
[test-bootstrap] database dialect: postgresql
25 passed, 1 warning in 4.64s
```

الفحوصات الأخرى:

```text
ruff check .              -> All checks passed
ruff format --check .     -> 42 files already formatted
mypy app --ignore-missing-imports -> Success: no issues found in 6 source files
alembic upgrade/downgrade/upgrade/check -> successful; No new upgrade operations detected.
manifest guard            -> manifest guard passed: 26 tenant predicates
```

Mutation الكامل:

```text
discovered=26 tested=19 classified=7
```

جميع الـ19 mutants المختبرة اكتُشفت، والـ7 survivors مصنفة equivalence مبررة: uniqueness العالمي للـUser/action، uniqueness الخاص بـidempotency، أو أن هوية المستخدم الموثقة مع tenant تحدد الصف نفسه. لا يوجد survivor غير مصنف ولا test-gap متبقٍ في هذه الجولة.

## أدلة قبل الإصلاح والقيود

- لم أعد تشغيل parent القديم في هذه الجولة أو أدّعي أن كل اختبار vulnerability فشل أمام parent؛ الأدلة السابقة الخاصة بمرحلة 1-د-ب موثقة في تقريرها. الجديد هنا هو اختبارات lifecycle والسباق وSMTP والفشل المحقون، وقد اجتازت بعد الإصلاح.
- اختبار دور `audit_insert_only` لم يُنفذ محلياً لغياب `AUDIT_ROLE_DATABASE_URL`؛ CI هو المكان المعتمد لهذا الاختبار.
- التشغيل الأول `bb06756` ليس أخضر؛ فشل فقط بسبب واجهة psycopg3 في assertion، وليس بسبب trigger. بعد التصحيح سيُثبت رابط التشغيل الأخضر الفعلي في النسخة النهائية من التقرير.
- warning الوحيد من dependency هو deprecation في `fastapi.telemetry`/OpenTelemetry، وليس فشلاً في الاختبارات.
- لم تبدأ 1-هـ أو G1، ولا توجد موافقة ضمنية عليهما. يتوقف العمل هنا بعد هذا التقرير إلى أن يراجع المدير 1-د-ج.
