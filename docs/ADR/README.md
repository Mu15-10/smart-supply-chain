# Architecture Decision Records

تسجل هذه المجلد قرارات تؤثر على سلوك API أو أمن SaaS أو النشر. الـADR لا يعني أن القرار مطبق بالكامل؛ يجب قراءة **الحالة** ونطاق التطبيق في كل ملف.

## القرارات المهمة

| ADR | الموضوع | الحالة | النطاق |
|---|---|---|---|
| [ADR-001](../adr/ADR-001-trusted-proxy-cidrs.md) | Trusted proxy CIDRs وX-Forwarded-For | Approved | اختيار client IP الآمن، fallback، IPv6، limits، واشتراط origin lockdown عند النشر. |
| [ADR-002](../adr/ADR-002-postgresql-rls.md) | PostgreSQL RLS | Prototype / recommendation | جُرب على جدولين فقط؛ لم يُطبق على جداول الإنتاج. يحتاج benchmark وموافقة قبل التفعيل الشامل. |
| [ADR-003](../adr/ADR-003-append-only-audit-log.md) | Append-only audit log | Approved | privileges وtriggers وحقول التدقيق وعدم تعديل السجل. |
| ADR-005 | Global edge flood control | Decision recorded | تأجيل bucket عالمي للـedge/Cloudflare بدلاً من budget application مشترك. |

## طريقة قراءة ADR

- **Approved:** القرار مقبول كمرجع للتنفيذ، مع بقاء بنود النشر أو التشغيل المذكورة فيه.
- **Prototype:** دليل تقني محدود، وليس تفويضاً لتغيير production schema.
- **Superseded:** لا تستخدمه إلا لفهم التاريخ.

أي route أو migration أو integration جديدة يجب أن تشير إلى ADR مناسب عند تغيير public behavior، auth boundary، tenant isolation أو deployment trust boundary. لا تبدأ migration شاملة أو refactor كبيراً اعتماداً على prototype غير معتمد.

## بوابة المشروع الحالية

آخر وحدة منفذة هي 1-د-ب: البريد والاستعادة والدعوات وplatform admin وTOTP وoutbox وsecond-factor hardening. التقرير في [PHASE-1D-B-REPORT.md](../PHASE-1D-B-REPORT.md) ويحتوي على CI والأدلة والنواقص. الانتقال إلى الوحدة التالية يحتاج قبول المدير الكتابي.
