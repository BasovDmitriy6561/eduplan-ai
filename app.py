import os
import uuid
import sqlite3
import json
from flask import Flask, render_template, request, jsonify
from dotenv import load_dotenv
import requests

from prompts import get_structure_prompt, get_module_detail_prompt, get_critic_prompt

# Загружаем переменные окружения
load_dotenv()

app = Flask(__name__)

# ============ ИНИЦИАЛИЗАЦИЯ БАЗЫ ДАННЫХ ============
def init_db():
    """Создает таблицу для планов и обновляет её при необходимости."""
    conn = sqlite3.connect('eduplan.db')
    cursor = conn.cursor()
    
    # Создаем таблицу, если её нет
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS plans (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            topic TEXT NOT NULL,
            duration TEXT,
            level TEXT,
            plan TEXT NOT NULL,
            progress TEXT DEFAULT '[]', 
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    
    # Проверяем, есть ли колонка progress (для старых баз данных)
    cursor.execute("PRAGMA table_info(plans)")
    columns = [col[1] for col in cursor.fetchall()]
    if 'progress' not in columns:
        cursor.execute("ALTER TABLE plans ADD COLUMN progress TEXT DEFAULT '[]'")
    
    conn.commit()
    conn.close()

init_db()

# ============ НАСТРОЙКИ GIGACHAT ============
GIGACHAT_CREDENTIALS = os.getenv("GIGACHAT_CREDENTIALS")
GIGACHAT_SCOPE = os.getenv("GIGACHAT_SCOPE", "GIGACHAT_API_PERS")
GIGACHAT_AUTH_URL = "https://ngw.devices.sberbank.ru:9443/api/v2/oauth"
GIGACHAT_API_URL = "https://gigachat.devices.sberbank.ru/api/v1/chat/completions"

def get_gigachat_token():
    headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json",
        "RqUID": str(uuid.uuid4()),
        "Authorization": f"Basic {GIGACHAT_CREDENTIALS}",
    }
    data = {"scope": GIGACHAT_SCOPE}
    response = requests.post(GIGACHAT_AUTH_URL, headers=headers, data=data, verify=False)
    response.raise_for_status()
    return response.json()["access_token"]

def ask_gigachat(prompt: str) -> str:
    token = get_gigachat_token()
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Authorization": f"Bearer {token}",
    }
    payload = {
        "model": "GigaChat",
        "messages": [
            {"role": "system", "content": "Ты помощник-методист."},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.7,
        "max_tokens": 2000,
    }
    response = requests.post(GIGACHAT_API_URL, headers=headers, json=payload, verify=False)
    response.raise_for_status()
    return response.json()["choices"][0]["message"]["content"]


# ============ МАРШРУТЫ ============

@app.route("/")
def index():
    return render_template("index.html")

@app.route("/generate", methods=["POST"])
def generate():
    data = request.get_json()
    topic = data.get("topic", "").strip()
    duration = data.get("duration", "1 месяц").strip()
    level = data.get("level", "начинающий").strip()

    if not topic:
        return jsonify({"error": "Укажите тему обучения"}), 400

    try:
        struct_prompt = get_structure_prompt(topic, duration, level)
        structure_text = ask_gigachat(struct_prompt)
        modules = [line.strip() for line in structure_text.split('\n') if line.strip() and line[0].isdigit()]
        
        if not modules:
            raise Exception("ИИ не смог составить структуру. Попробуйте переформулировать тему.")

        detailed_plan = f"# План обучения: {topic}\n\n"
        detailed_plan += f"**Срок:** {duration} | **Уровень:** {level}\n\n---\n\n"
        
        for module in modules:
            module_clean = module.strip().lstrip('0123456789.- ')
            module_prompt = get_module_detail_prompt(topic, level, module_clean)
            module_details = ask_gigachat(module_prompt)
            detailed_plan += f"## {module}\n\n{module_details}\n\n---\n\n"

        critic_prompt = get_critic_prompt(detailed_plan)
        final_plan = ask_gigachat(critic_prompt)

        # Сохраняем в БД (по умолчанию прогресс - пустой список '[]')
        conn = sqlite3.connect('eduplan.db')
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO plans (topic, duration, level, plan, progress) VALUES (?, ?, ?, ?, '[]')",
            (topic, duration, level, final_plan)
        )
        plan_id = cursor.lastrowid
        conn.commit()
        conn.close()

        return jsonify({"plan": final_plan, "id": plan_id})

    except Exception as e:
        print(f"[ERROR] {e}")
        return jsonify({"error": f"Ошибка при генерации: {str(e)}"}), 500

@app.route("/history", methods=["GET"])
def get_history():
    conn = sqlite3.connect('eduplan.db')
    cursor = conn.cursor()
    cursor.execute("SELECT id, topic, duration, level, created_at FROM plans ORDER BY created_at DESC LIMIT 20")
    rows = cursor.fetchall()
    conn.close()
    history = [{"id": r[0], "topic": r[1], "duration": r[2], "level": r[3], "created_at": r[4]} for r in rows]
    return jsonify(history)

@app.route("/plan/<int:plan_id>", methods=["GET"])
def get_plan(plan_id):
    conn = sqlite3.connect('eduplan.db')
    cursor = conn.cursor()
    cursor.execute("SELECT plan, progress FROM plans WHERE id = ?", (plan_id,))
    row = cursor.fetchone()
    conn.close()
    if row:
        # Возвращаем и план, и прогресс (список отмеченных модулей)
        return jsonify({"plan": row[0], "progress": json.loads(row[1])})
    else:
        return jsonify({"error": "План не найден"}), 404

# НОВЫЙ МАРШРУТ: Сохранение прогресса
@app.route("/save_progress", methods=["POST"])
def save_progress():
    data = request.get_json()
    plan_id = data.get("plan_id")
    progress = data.get("progress") # Это массив, например ["Модуль 1", "Модуль 3"]

    if not plan_id:
        return jsonify({"error": "Нет ID плана"}), 400

    try:
        conn = sqlite3.connect('eduplan.db')
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE plans SET progress = ? WHERE id = ?",
            (json.dumps(progress, ensure_ascii=False), plan_id)
        )
        conn.commit()
        conn.close()
        return jsonify({"status": "ok"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/share/<int:plan_id>")
def share_plan(plan_id):
    conn = sqlite3.connect('eduplan.db')
    cursor = conn.cursor()
    cursor.execute("SELECT topic, plan FROM plans WHERE id = ?", (plan_id,))
    row = cursor.fetchone()
    conn.close()

    if not row:
        return "План не найден", 404
    
    topic, plan_text = row
    return render_template("share.html", topic=topic, plan_text=plan_text)

if __name__ == "__main__":
    app.run(debug=True, port=5000)