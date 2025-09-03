# Telegram Tic-Tac-Toe Bot 🎮

Игра "Крестики-нолики" для Telegram с режимами 3x3 / 6x6 / 8x8, матчмейкингом, рейтингом, топ-10 и магазином скинов.

## Запуск локально
```bash
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt
export BOT_TOKEN=ТВОЙ_ТОКЕН   # Windows: set BOT_TOKEN=ТВОЙ_ТОКЕН
python bot.py
