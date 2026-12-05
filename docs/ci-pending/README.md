# CI — حالة النشر والتحقق

كان هذا المجلد مخصصاً لنسخة CI المرشحة قبل امتلاك صلاحية كتابة workflows. تم الآن نشر workflow الفعلي في `.github/workflows/ci.yml`، ولم يعد هذا المجلد هو المصدر التنفيذي للـCI.

## ما يفعله CI المنشور

- يشغل PostgreSQL وRedis كـservice containers.
- يثبت Python dependencies من `backend/uv.lock` عبر `uv sync --locked`.
- يطبع dialect قاعدة الاختبار ويتحقق من PostgreSQL فعلياً.
- يشغل Ruff وformat وmypy.
- يشغل Alembic upgrade/downgrade/upgrade/check.
- يشغل pytest الكامل، بما في ذلك اختبارات Redis/PostgreSQL التي لا تعمل على SQLite فقط.
- يبني Dashboard ويفحص `npm audit`.
- يشغل `pip-audit` وSemgrep (`p/python` و`p/security-audit`) وفحص الأسرار.
- يشغل اختبارات migration وcontainer/smoke عند توفر متطلباتها.

## آخر دليل أخضر

[GitHub Actions run 47533487093](https://github.com/Mu15-10/smart-supply-chain/actions/runs/47533487093)

- Commit: `464297c`
- Branch: `hardening/phase-0`
- النتيجة: success

## ملفات هذا المجلد

- `ci.yml.txt`: نسخة تاريخية/مرشحة من مرحلة النشر الأولى، وليست بديلاً عن `.github/workflows/ci.yml`.

عند تعديل workflow، يجب تثبيت actions على commit SHA حقيقي، الحفاظ على `contents: read` ما لم يوجد سبب موثق، وعدم اعتبار CI قبولاً نهائياً إلا إذا كانت قاعدة الاختبار PostgreSQL وRedis الحقيقيين مستخدمين فعلاً.
