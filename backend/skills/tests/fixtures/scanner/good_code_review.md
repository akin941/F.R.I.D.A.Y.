---
name: kod-inceleme
description: "Bir PR'ı incelerken kullan: doğruluk, testler, güvenlik."
---
# Kod incelemesi

1. Önce değişikliğin amacını bir cümleyle yaz.
2. Testleri çalıştır:

```bash
uv run pytest -q
npm test
```

3. Bağımlılık eklendiyse (`pip install` ya da `npm install`) sürümünün sabit
   olduğunu kontrol et.
4. Parola, API anahtarı ya da token koda yazılmışsa bunu "credential" bulgusu
   olarak işaretle; değeri yorumda tekrar etme.
5. Belgeler için https://docs.python.org/3/ ve https://react.dev/ yeterli.

Aile emojisi 👨‍👩‍👧 ve kalp ❤️ gibi ZWJ dizileri sorun değildir.
