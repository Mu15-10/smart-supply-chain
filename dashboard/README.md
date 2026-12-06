# لوحة مدار الإمداد — Smart Supply Chain Dashboard

واجهة ويب عربية RTL ومتجاوبة لإدارة سلسلة التوريد، مبنية بـReact 19 وVite. تعرض التشغيل، الموردين، المنتجات، المستودعات، المخزون وأوامر الشراء.

## الحالة الحالية

- الوضع الافتراضي **Demo** ببيانات تجريبية واضحة.
- الربط بالـAPI الحقيقي مجهز عبر `VITE_API_MODE=live` لكنه يحتاج Backend منشوراً وCORS/HTTPS مضبوطين.
- لا توجد مطالبة بأن الواجهة وحدها تمثل نظام SaaS إنتاجياً؛ المصادقة والعزل الفعليان يفرضان في الـBackend.
- التصميم العربي RTL هو الأساس، وتوجد وثائق الهوية والتصميم في `DESIGN.md` و`IDENTITY-PLAN.md`.

## التشغيل

```bash
npm ci
npm run dev
```

يفتح Vite عادةً على `http://localhost:5173`.

## بناء الإنتاج

```bash
npm run build
npm run preview
```

الأمر `npm run build` ينتج ملفات static قابلة للنشر على GitHub Pages أو Cloudflare Pages أو أي static host، بشرط ضبط API origin وCSP وCORS.

## إعداد API live

أنشئ إعدادات البيئة التي يدعمها التطبيق، ومن بينها:

```bash
VITE_API_MODE=live
VITE_AUTH_URL=http://localhost:8001
VITE_SUPPLIER_URL=http://localhost:8002
VITE_INVENTORY_URL=http://localhost:8003
VITE_ORDER_URL=http://localhost:8004
```

في الإنتاج استبدل العناوين بـHTTPS، وأضف أصل الواجهة إلى `ALLOWED_ORIGINS` في Backend. لا تضع secrets backend داخل متغيرات `VITE_*` لأن Vite يضمّنها في bundle العام.

## التحقق

```bash
npm ci
npm run build
npm audit --audit-level=high
```

الـpackage lock ملتزم بالمستودع. لا توجد حالياً مجموعة اختبارات frontend مستقلة؛ التحقق الحالي هو build وaudit، مع اعتماد اختبارات العزل والصلاحيات على Backend HTTP.

## علاقة الواجهة بالـBackend

المستودع الحالي هو:

`https://github.com/Mu15-10/smart-supply-chain`

تشغيل Backend محلياً موثق في [README الجذر](../README.md) و[README الخلفية](../backend/README.md). مسارات API وأشكال الاستجابات جزء من عقد التوافق ولا ينبغي تغييرها أثناء تحسين الواجهة أو فصل Backend.

## ما ينقص للعرض الإنتاجي

- نشر Backend وقواعد PostgreSQL/Redis؛ MongoDB أزيل من runtime في المرحلة 1-هـ.
- HTTPS وCORS وCSP وorigin lockdown.
- تدفق login/invitation حقيقي مربوط بالـAPI والتحقق من حالات 401/403/404.
- اختبارات E2E للواجهة مع API تجريبي.
- CI خاص بالـvisual/E2E عند اعتماد تصميم نهائي.
