# QuizDrop

**Claude writes the test. QuizDrop runs it.**

A teacher asks their own Claude for a quiz. Claude writes the questions and sends them to QuizDrop over MCP.
The teacher edits and publishes the quiz, then shares one link. Students take a timed test on their phones and it is graded instantly.
Results stay in QuizDrop, and Claude can read them back to explain weak topics.

**No AI inside.** QuizDrop has no OpenAI, Anthropic or other AI keys. Grading compares each answer with the answer key in plain Python.
All the thinking and writing is done by the customer's own Claude plan.

---

## What's in here

```
main.py             web app + MCP endpoint in one process
mcp_server.py       the 6 MCP tools Claude can use
db.py               database (SQLite locally, Postgres in production) + grading
*.html, style.css, common.js   landing page, teacher dashboard, quiz editor + results, student test page
render.yaml         one-click deploy settings for Render
```

**MCP tools:** `create_quiz`, `list_quizzes`, `get_quiz`, `add_questions`, `set_published`, `get_results`

**Pages**

| URL | Who | What |
|---|---|---|
| `/` | anyone | landing page, create a classroom |
| `/w/<key>` | teacher | dashboard + personal Claude connector link |
| `/w/<key>/quiz/<id>` | teacher | edit questions, publish, see results, download CSV |
| `/q/<id>` | students | take the timed test, see score + explanations |
| `/w/<key>/mcp` | Claude | MCP endpoint for that teacher's classroom |
| `/mcp` | Claude | MCP endpoint for the shared demo classroom (`/w/demo`) |

There are no passwords. Each classroom has a secret link, like a Google Docs share link.

---

## 1. Run it on your laptop (5 min)

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
uvicorn main:app --reload
```

Open http://localhost:8000. Locally it uses a SQLite file (`quizdrop.db`).

To test the MCP tools without Claude:
```bash
npx @modelcontextprotocol/inspector
```
Choose **Streamable HTTP** and enter the URL `http://localhost:8000/mcp`.

---

## 2. Put it live (about 20 min)

### a) Push to GitHub
```bash
git init && git add . && git commit -m "QuizDrop"
```
Create an empty repo on github.com, then run the two `git remote add` / `git push` lines GitHub shows you.

### b) Free Postgres database: Neon
1. Sign up at **neon.tech** and create a project.
2. Copy the **connection string**. It looks like `postgresql://user:pass@ep-xxx.aws.neon.tech/neondb?sslmode=require`.

Don't use SQLite on a free host: its disk is wiped when the app restarts.

### c) Host: Render
1. Sign up at **render.com** with GitHub, then choose **New → Blueprint** and pick your repo. Render reads `render.yaml`.
2. When it asks for environment variables:
   - `DATABASE_URL` = the Neon connection string
   - `PUBLIC_URL` = leave empty for now
3. Deploy. You'll get a URL like `https://quizdrop-xxxx.onrender.com`.
4. Go back to **Environment**, set `PUBLIC_URL` to that URL (no trailing slash), and save. It redeploys.
5. Open `https://quizdrop-xxxx.onrender.com/health`. It should show `{"ok":true}`.

(If you skip the Blueprint, choose **New → Web Service** and use
build command `pip install -r requirements.txt` and
start command `uvicorn main:app --host 0.0.0.0 --port $PORT --proxy-headers --forwarded-allow-ips="*"`.)

### d) Keep it awake
Render's free tier sleeps after about 15 minutes idle, and the first request then takes about 50 seconds. That can make Claude's connection time out during review.
Create a free monitor at **uptimerobot.com** (or cron-job.org) that opens `https://quizdrop-xxxx.onrender.com/health` every 5–10 minutes.

---

## 3. Connect it to Claude

1. In Claude (web or desktop), open **Settings → Connectors**.
2. Click **Add custom connector**.
3. Name: `QuizDrop`. URL: your connector link:
   - the demo classroom: `https://quizdrop-xxxx.onrender.com/mcp`
   - or your own classroom: open the site, create a classroom, and copy the link shown on the dashboard (`…/w/<key>/mcp`)
4. No authentication is needed, so just click **Add**.
5. In a new chat, make sure QuizDrop is switched on in the tools menu.

Notes: the Free Claude plan allows one custom connector. The URL must be `https` on the normal port, which Render gives you.

**Try:**
> Make a 10-question MCQ test on Newton's laws for Class 9, 15 minutes, mixed difficulty, and put it in QuizDrop.

Open the teacher link Claude gives you, edit a question, flip **Publish**, and open the student link on your phone.
Then go back to Claude:
> How did my class do on the Newton's laws quiz? Which topics should I re-teach?

---

## 4. Demo script for the video (2 min)

1. **Claude** (0:00–0:30): type the "make a test" prompt above. Show Claude calling `create_quiz` and replying with two links.
2. **QuizDrop editor** (0:30–1:00): open the teacher link, fix one question's wording, change an option, press **Save**, flip **Publish**.
3. **Phone** (1:00–1:30): open the student link (phone, or browser dev-tools phone view). Enter a name, answer, submit, and show the score and explanations. Do it twice with different names so results look real.
4. **Results** (1:30–1:45): open the **Results** tab and show the class average, by-topic bars and most common wrong answer.
5. **Back in Claude** (1:45–2:00): ask "How did my class do?" Claude calls `get_results` and explains the weak topic.

Do one full practice run before recording. Also do one run right after waking the server, so it doesn't hit a cold start on camera.

---

## 5. What to submit

1. **Video:** YouTube (Unlisted) or Google Drive link set to "Anyone with the link".
2. **Live app:** `https://quizdrop-xxxx.onrender.com`
   - Demo classroom (no login): `https://quizdrop-xxxx.onrender.com/w/demo`
   - A sample student link: copy one from the demo dashboard
3. **MCP link:** `https://quizdrop-xxxx.onrender.com/mcp`, plus the 5 steps in section 3.

---

## Proof there's no AI inside

```bash
grep -niE "openai|anthropic|api[_-]?key|gemini" *.py *.html *.js requirements.txt   # → no results
```
Dependencies: `mcp` (the protocol plug), `fastapi`, `uvicorn`, `SQLAlchemy`, `psycopg2-binary`. That's all.
