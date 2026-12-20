# Lampa UA Local

Власний безкоштовний бекенд (Python / FastAPI) та JS-плагін для **Lampa**, який шукає фільми й серіали українською мовою та віддає прямі посилання (`.m3u8` / `.mp4`) у плеєр.

## Можливості
- **FastAPI бекенд** з увімкненим CORS, TTL-кешуванням пошуку (за замовчуванням 20 хв), таймаутами `httpx` та логуванням запитів.
- **Модульні парсери** у `app/parsers/` (`BaseParser`, `UakinoParser`, `MockParser`) з виносом доменів у `.env`.
- **Динамічна роздача `/plugin.js`**: адреса `API_URL` підставляється автоматично на основі `request.base_url`.
- **Зручний інтерфейс у Lampa**:
  - Кнопка **«Дивитись UA»** у картці фільму/серіалу.
  - Підтримка пульта Android TV (`Lampa.Scroll` + `Lampa.Controller`).
  - Окремі фільтри **«Озвучка»** та **«Сезон»**, миттєве оновлення списку серій і передача всього сезону в `Lampa.Player.playlist`.
  - Позначка переглянутих серій зі збереженням у `Lampa.Storage`.

---

## Швидкий запуск (Docker)

1. Скопіюйте файл конфігурації:
   ```bash
   cp .env.example .env
   ```
   *(За замовчуванням у `.env.example` увімкнено `USE_MOCK=true` для швидкої перевірки інтерфейсу в Lampa. Для реального парсингу встановіть `USE_MOCK=false`.)*

2. Запустіть контейнер:
   ```bash
   docker compose up -d --build
   ```

3. Перевірте роботу:
   ```bash
   curl http://localhost:8000/health
   ```

---

## Запуск у Debian 12/13 LXC (Proxmox) без Docker

```bash
apt update && apt install -y python3 python3-venv python3-pip
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

---

## Підключення в Lampa

1. Відкрийте **Lampa** -> **Налаштування** -> **Розширення (Plugins)**.
2. Натисніть **Додати плагін** і вкажіть адресу вашого сервера:
   ```text
   http://<IP_ВАШОГО_СЕРВЕРА>:8000/plugin.js
   ```
   Наприклад: `http://192.168.1.50:8000/plugin.js`.
3. Перезавантажте Lampa — у картках фільмів та серіалів з'явиться кнопка **«Дивитись UA»**.
