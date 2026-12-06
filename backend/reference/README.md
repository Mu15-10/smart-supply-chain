# الحزمة المرجعية — Smart Supply Chain / مدار الإمداد

هذه الحزمة هي **تصميم مرجعي مستقبلي** لنظام إدارة سلسلة توريد متكامل، وليست وصفاً لكل ما هو منشور أو منفذ حالياً في Backend. تحتوي على تصور للتكاملات، الأحداث، التنبؤ، RFID/IoT، التحسين اللوجستي، observability وKubernetes.

للوضع التنفيذي الحالي اقرأ:

- [README الجذر](../../README.md)
- [README Backend](../README.md)
- [العمارة الحالية](../../docs/ARCHITECTURE.md)
- [تقرير 1-د-ب](../../docs/PHASE-1D-B-REPORT.md)

## الفرق بين المرجع والتنفيذ الحالي

التصميم المرجعي يقترح PostgreSQL وMongoDB وKafka وRedis وObject Storage وKubernetes وخدمات bounded contexts منفصلة. التنفيذ الحالي هو FastAPI modular monolith يستخدم PostgreSQL وRedis وPostgreSQL outbox؛ أزيل MongoDB من runtime في 1-هـ. Kafka وKubernetes وObject Storage وmicroservices وML وRFID/IoT ليست مكونات مكتملة في الفرع الحالي.

المرجع يذكر نطاق MVP ونسخة كاملة لمدة 12 أسبوعاً، لكنه ليس وعداً زمنياً ولا معيار قبول تلقائياً. أي ميزة لا يثبتها كود أو اختبار أو تقرير قبول يجب اعتبارها **مخططة فقط**.

## ما تغطيه الوثائق المرجعية

- `architecture.md`: الحدود المقترحة للخدمات، Kafka، قواعد البيانات، التخزين، Kubernetes والمراقبة.
- `data-api.md`: schema وعقود الأحداث وواجهات API المقترحة وidempotency.
- `plan-security.md`: خطة التنفيذ، RBAC/2FA، SLOs، CI/CD، الاختبارات والمخاطر.
- `diagrams/`: مخططات Mermaid قابلة للرسم ومخرجاتها البصرية.

## النطاق المقترح

التصميم يغطي إدارة الموردين والأصناف والمخزون وأوامر الشراء والشحن والاستلام، مع workflows للتكامل مع ERP/WMS/TMS، أحداث RFID/IoT، تنبيهات low-stock والانتهاء، اقتراحات replenishment، تقارير تنفيذية، وتكاملات carriers/e-commerce/payment.

كما يفرض التصميم مبادئ مهمة: عدم تنفيذ قرار شراء آلي نهائي دون مراجعة بشرية، عدم تخزين أسرار داخل Workflow JSON، توقيع webhooks أو حمايتها بـmTLS/API keys، deduplication وreplay protection، ووجود audit/idempotency/DLQ/replay للعمليات الخارجية.

## ما يجب اعتماده قبل تحويل المرجع إلى تنفيذ

قبل Sprint تكاملات مستقل يجب تحديد أنظمة ERP/WMS/TMS الفعلية، أحجام الطلبات وSKU والمستودعات، الأجهزة ومعدل الأحداث، تعريف دقة التنبؤ، قيود المسارات والمرور، الدولة والامتثال وموقع البيانات ومدة الاحتفاظ بالـPII، ومزودي OIDC/KMS/observability والميزانية.

يجب كذلك إجراء contract tests وload tests وbackup/restore وrollback وpilot SLOs قبل إعلان أي تكامل أو ML جاهزاً للإنتاج. لا تُستخدم هذه الحزمة وحدها كدليل على وجود Kafka أو Kubernetes أو integrations فعلية.

## الحالة

- **التصميم:** مرجع قابل للتنفيذ بعد اعتماد القرارات المفتوحة.
- **التطبيق الحالي:** موجود في المستودع الرئيسي، و1-د-ج مقبولة نهائياً و1-هـ قيد مراجعة المدير.
- **النشر الإنتاجي:** لم يُعتمد بعد؛ يلزم استكمال bootstrap والمراقبة وSMTP الخارجي وقرارات البنية والتكاملات.
