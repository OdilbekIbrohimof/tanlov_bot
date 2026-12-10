TANLOV BOTI - ISHGA TUSHIRISH QO'LLANMASI

FAYLLAR
bot.py             - bot kodi
requirements.txt   - kutubxonalar ro'yxati
env.example.txt    - sozlama namunasi (nomini .env ga o'zgartiring)

QADAMLAR
1. Python 3.10+ o'rnating (Windows: "Add Python to PATH" ni belgilang).
2. Barcha fayllarni bitta papkaga soling.
3. @BotFather da /newbot orqali bot yarating va tokenni oling.
4. @userinfobot orqali o'z ID raqamingizni oling.
5. env.example.txt nomini .env ga o'zgartiring va to'ldiring:
     BOT_TOKEN=tokeningiz
     ADMIN_IDS=ID raqamingiz
6. Papkada terminal oching.
   Windows:
     py -m venv venv
     venv\Scripts\activate
     pip install -r requirements.txt
     python bot.py
   Mac/Linux:
     python3 -m venv venv
     source venv/bin/activate
     pip install -r requirements.txt
     python3 bot.py
7. Botni kanalga administrator qiling (post yuborish huquqi bilan).
8. Botga /start yozing, "Kanalni ulash" ni bosib @kanal_nomi yuboring.
9. Ishtirokchilar botga /start bossin yoki ro'yxatni qo'lda yuklang.
10. "Tanlovni boshlash" orqali sinab ko'ring.

BUYRUQLAR (faqat adminlar uchun)
/start yoki /menu          - boshqaruv menyusi
/maxsus @user | Ism        - tashkilotchi tanlovi (natijada alohida ko'rsatiladi)
/maxsus                    - ro'yxatni ko'rish
/maxsus clear              - ro'yxatni tozalash

MAXSUS BO'LIM NOMI
Sozlamalar -> "Maxsus bo'lim nomi" orqali tanlanadi:
Tashkilotchi tomonidan taqdirlanganlar / Hakamlar tanlovi / Eng faol a'zolar.
