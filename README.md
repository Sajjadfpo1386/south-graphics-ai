# South Graphics v1.1

ربات انتشار الهام‌های طراحی گرافیک در تلگرام با دو منبع:
- Openverse API
- Wikimedia Commons

## راه‌اندازی
1. محتویات این پوشه را در ریشه مخزن GitHub قرار دهید.
2. در تلگرام، ربات باید مدیر کانال باشد و اجازه ارسال پیام داشته باشد.
3. در GitHub از مسیر Settings → Secrets and variables → Actions، مقدار `BOT_TOKEN` را تنظیم کنید.
4. مقدار `CHANNEL_ID` را نیز روی `@SouthGraphicsnews` بگذارید (یا اگر کانال خصوصی است شناسه عددی کانال را وارد کنید).
5. از Actions گردش‌کار South Graphics Publisher را با Run workflow اجرا کنید.

## منابع و مجوزها
Openverse و Wikimedia برای یافتن رسانه‌های دارای مجوز آزاد استفاده می‌شوند. کد جست‌وجوی Openverse را به مجوزهای CC0، Public Domain، CC BY و CC BY-SA محدود می‌کند و مجوزهای NC و ND را رد می‌کند.
با وجود فیلترها، پیش از بازنشر هر اثر صفحه اصلی و شرایط مجوز همان اثر را بررسی کنید؛ داده‌های مجوز ممکن است ناقص یا نادرست باشند.

## تنظیمات اختیاری
- `MAX_POSTS_PER_RUN`: تعداد پست در هر اجرا (پیش‌فرض 3).
- `CHANNEL_ID`: مقصد تلگرام (پیش‌فرض `@SouthGraphicsnews`).
