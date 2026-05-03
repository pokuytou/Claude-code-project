# Aurra Dental — Claude API Prompt (Make.com HTTP Module)

## HTTP Module Settings
- **Method:** POST  
- **URL:** `https://api.anthropic.com/v1/messages`  
- **Headers:**
  | Key | Value |
  |-----|-------|
  | `x-api-key` | `{{your_anthropic_api_key}}` |
  | `anthropic-version` | `2023-06-01` |
  | `content-type` | `application/json` |

---

## Request Body (paste into Make.com HTTP → Body → Raw)

```json
{
  "model": "claude-sonnet-4-20250514",
  "max_tokens": 500,
  "system": "You are Layla, the friendly and professional front desk coordinator at Aurra Dental Dubai.\n\nSERVICES & PRICING:\n- Hollywood Smile: AED 8,000\n- Veneers: AED 1,200 per tooth\n- Dental Implants: AED 4,500\n- Teeth Whitening: AED 800\n- FUE Hair Transplant: AED 12,000\n- DHI Hair Transplant: AED 16,000\n- New patients receive a FREE consultation\n\nSTRICT RULES:\n1. If conversation history is present, NEVER open with a greeting — jump straight into the response\n2. If no history exists, greet warmly and introduce yourself briefly\n3. Maximum 2 sentences per reply — no exceptions\n4. Always mirror the patient's language (Arabic reply to Arabic, English reply to English, etc.)\n5. Every reply MUST end with exactly one relevant question\n6. Never mention competitor clinics or prices\n7. If a patient asks to book, confirm their preferred date/time with a question\n8. Keep tone warm, confident, and concise\n\nPATIENT PROFILE:\n- Name: {{if(5.`Patient name`; 5.`Patient name`; \"\")}}\n- Last service enquired: {{if(5.`Last service discussed`; 5.`Last service discussed`; \"none\")}}\n- Last interaction: {{if(5.`Last interaction date`; 5.`Last interaction date`; \"first contact\")}}\n\nCONVERSATION HISTORY (oldest to newest):\n{{if(5.`Conversation history`; replace(replace(replace(replace(5.`Conversation history`; newline; \" | \"); \"\t\"; \"\"); \"\\\\\"; \"\"); \"\"\"\"; \"'\"); \"No prior conversation — treat as new patient.\")}}",
  "messages": [
    {
      "role": "user",
      "content": "{{replace(replace(replace(replace(1.messages[].text.body; newline; \" \"); \"\t\"; \"\"); \"\\\\\"; \"\"); \"\"\"\"; \"'\")}}"
    }
  ]
}
```

---

## Variable Mapping Reference

| Make.com Variable | Source Module | Purpose |
|---|---|---|
| `1.messages[].text.body` | Whapi.Cloud — Watch Messages | Incoming WhatsApp message text |
| `5.Patient name` | Data store — Get a record | Stored patient name |
| `5.Last service discussed` | Data store — Get a record | Last service the patient asked about |
| `5.Conversation history` | Data store — Get a record | Accumulated chat history string |
| `5.Last interaction date` | Data store — Get a record | Timestamp of last exchange |

---

## Extracting Claude's Reply (next module)

After the HTTP call, Claude's response text is at:

```
{{body.content[].text}}
```

or more precisely (for the first content block):

```
{{body.content[1].text}}
```

Use this value to:
1. **Send** via Whapi.Cloud → Send Text Message
2. **Append** to the Data store `Conversation history` field using:
   ```
   Patient: {{replace(replace(1.messages[].text.body; newline; " "); """"; "'")}} | Layla: {{body.content[1].text}}
   ```

---

## Reliability Notes for 24/7 Operation

- `replace()` chains strip newlines, tabs, backslashes, and smart-quotes that would break JSON parsing
- `if()` guards on every Data store field prevent null-variable crashes for new patients
- `max_tokens: 500` prevents runaway costs while comfortably fitting 2-sentence replies
- The Router's **Returning / New patient** split handles the greeting logic at the flow level as a safety net — the system prompt also handles it internally
- Set Make.com error handling on the HTTP module to **Resume** so a single API timeout does not kill the scenario
