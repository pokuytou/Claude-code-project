# Utopyaai — AI Lead Capture System (Local Simulation)

A local simulation of the Make.com "Core scenario" for Utopyaai dental clinic automation.  
Receives patient inquiries from WhatsApp, Instagram, and website forms → replies instantly via Claude AI → qualifies intent → logs the lead.

---

## File Structure

```
utopyaai-lead-capture/
├── src/
│   ├── prompt.js        # System prompt builder (customise per clinic here)
│   ├── core.js          # Core pipeline: Claude API → intent → log
│   └── server.js        # Express webhook server (simulates Make.com scenario)
├── test/
│   └── test-payloads.js # Fires 3 test payloads and prints results
├── leads.json           # Auto-created lead log (git-ignored)
├── .env                 # Your secrets (git-ignored, copy from .env.example)
├── .env.example         # Template for .env
├── .gitignore
└── package.json
```

---

## Prerequisites

- Node.js v18 or later
- An Anthropic API key ([get one here](https://console.anthropic.com/))

---

## Setup

### 1. Install dependencies

```bash
npm install
```

### 2. Set your API key

Copy the example env file and add your key:

```bash
cp .env.example .env
```

Open `.env` and replace the placeholder:

```
ANTHROPIC_API_KEY=sk-ant-api03-YOUR_REAL_KEY_HERE
```

---

## Running the server

```bash
node src/server.js
```

You should see:

```
 Utopyaai Lead Capture Server
-----------------------------------
 Listening on http://localhost:3000
 Webhook endpoint: POST /webhook
 Health check:     GET  /health
-----------------------------------
```

---

## Running the tests

With the server running in one terminal, open a second terminal and run:

```bash
node test/test-payloads.js
```

This fires three payloads (WhatsApp, Instagram, Website) and prints:
- The raw request payload
- The HTTP response with `intent` and `reply`
- A summary intent tag for each lead

After the test completes, open `leads.json` to see all three records logged with timestamps.

---

## Manual webhook test (curl)

```bash
curl -X POST http://localhost:3000/webhook \
  -H "Content-Type: application/json" \
  -d '{
    "patient_name": "Ahmed",
    "patient_phone": "971501234567",
    "message": "Hi I need a teeth cleaning",
    "source": "whatsapp"
  }'
```

Expected response shape:

```json
{
  "status": "ok",
  "intent": "wants_info",
  "reply": "Hi Ahmed! We'd love to help with a teeth cleaning..."
}
```

---

## Customising the clinic profile

Open `src/prompt.js` and edit the `CLINIC_CONFIG` object at the top:

```js
const CLINIC_CONFIG = {
  clinicName:   "Your Clinic Name",
  location:     "City, Country",
  services:     "comma-separated list of services",
  openingHours: "Mon–Sat 9 AM – 6 PM",
  bookingLink:  "https://calendly.com/your-link",
  currency:     "AED",
  language:     "English",
  tone:         "warm and professional",
};
```

No other file needs to change — the system prompt is rebuilt on every request.

---

## Intent tags explained

| Intent | Meaning | Make.com action |
|---|---|---|
| `ready_to_book` | Patient wants an appointment or asked for the booking link | Send reply + Calendly link via WhatsApp/Instagram |
| `wants_info` | Patient has questions before committing | Send informational reply, follow up in 24h |
| `unqualified` | Spam, off-topic, or not a genuine lead | Log only, no follow-up |

---

## Lead log format (`leads.json`)

```json
[
  {
    "timestamp": "2026-04-09T10:23:45.000Z",
    "source": "whatsapp",
    "patient_name": "Ahmed",
    "patient_phone": "971501234567",
    "message": "Hi I need a teeth cleaning",
    "intent": "wants_info",
    "reply": "Hi Ahmed! We'd be happy to help..."
  }
]
```

---

## Moving to Make.com

When you're ready to build the real Make.com scenario:

1. The **HTTP module** in Make.com replaces `server.js` — it receives the webhook from 360Dialog / Instagram / Typeform.
2. The **Claude (Anthropic) module** replaces `core.js → callClaude()` — paste the system prompt from `prompt.js` directly into the module.
3. The **JSON Parse module** replaces `parseClaudeResponse()` — parse the `reply` and `intent` fields.
4. A **Router module** branches on `intent` value.
5. The **Google Sheets module** replaces `logLead()` — append a row with the same fields.
6. The **360Dialog / Instagram module** sends `reply` back to the patient.
