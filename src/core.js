/**
 * core.js
 * Core lead-processing logic. This mirrors what the Make.com "Core scenario"
 * does: receive a standardised payload, call Claude, parse intent, log lead.
 *
 * Exported function: processLead(payload) → { reply, intent }
 */

const fs      = require("fs");
const path    = require("path");
const Anthropic = require("@anthropic-ai/sdk");
const { buildSystemPrompt } = require("./prompt");

// Path to the local lead log file (created automatically if missing)
const LEADS_FILE = path.join(__dirname, "..", "leads.json");

// Claude model — swap to another claude-* model if needed
const MODEL = "claude-sonnet-4-6";

// ---------------------------------------------------------------------------
// Initialise Anthropic client
// Reads ANTHROPIC_API_KEY from environment (loaded by dotenv in server.js)
// ---------------------------------------------------------------------------
const anthropic = new Anthropic();

// ---------------------------------------------------------------------------
// callClaude
// Sends the patient message + system prompt to Claude and returns the raw
// text response. Claude is instructed to return JSON only (see prompt.js).
// ---------------------------------------------------------------------------
async function callClaude(patientMessage, patientName) {
  const systemPrompt = buildSystemPrompt();

  // Prefix the message with the patient's name so Claude can personalise
  const userContent = patientName
    ? `Patient name: ${patientName}\nMessage: ${patientMessage}`
    : patientMessage;

  const message = await anthropic.messages.create({
    model: MODEL,
    max_tokens: 512,
    system: systemPrompt,
    messages: [
      { role: "user", content: userContent },
    ],
  });

  // The response content is an array of content blocks; grab the first text block
  const rawText = message.content
    .filter((block) => block.type === "text")
    .map((block) => block.text)
    .join("");

  return rawText;
}

// ---------------------------------------------------------------------------
// parseClaudeResponse
// Parses Claude's JSON response. Falls back gracefully if the model produces
// unexpected output (shouldn't happen with the strict prompt, but defensive).
// ---------------------------------------------------------------------------
function parseClaudeResponse(rawText) {
  // Strip accidental code fences in case the model adds them despite instructions
  const cleaned = rawText
    .replace(/^```json\s*/i, "")
    .replace(/^```\s*/i, "")
    .replace(/```\s*$/i, "")
    .trim();

  try {
    const parsed = JSON.parse(cleaned);

    // Validate required fields
    if (typeof parsed.reply !== "string" || typeof parsed.intent !== "string") {
      throw new Error("Missing reply or intent field in Claude response");
    }

    // Normalise intent to one of the three allowed values
    const validIntents = ["ready_to_book", "wants_info", "unqualified"];
    const intent = validIntents.includes(parsed.intent) ? parsed.intent : "wants_info";

    return { reply: parsed.reply.trim(), intent };

  } catch (err) {
    // Last-resort fallback: return the raw text as the reply with a safe intent
    console.error("[core] JSON parse error — using fallback:", err.message);
    return {
      reply: cleaned || "Thank you for reaching out! A team member will be with you shortly.",
      intent: "wants_info",
    };
  }
}

// ---------------------------------------------------------------------------
// logLead
// Appends the lead record to leads.json. Creates the file if it doesn't exist.
// ---------------------------------------------------------------------------
async function logLead(record) {
  let leads = [];

  // Load existing leads if the file already exists
  if (fs.existsSync(LEADS_FILE)) {
    try {
      const raw = fs.readFileSync(LEADS_FILE, "utf8");
      leads = JSON.parse(raw);
      if (!Array.isArray(leads)) leads = [];
    } catch {
      leads = [];
    }
  }

  leads.push(record);

  // Write back with 2-space indentation for readability
  fs.writeFileSync(LEADS_FILE, JSON.stringify(leads, null, 2), "utf8");
  console.log(`[core] Lead logged → leads.json (${leads.length} total)`);
}

// ---------------------------------------------------------------------------
// processLead (main export)
// Orchestrates the full pipeline for one incoming patient message.
//
// @param {object} payload
//   - patient_name  {string}  Display name of the patient
//   - patient_phone {string}  Phone number (used as unique identifier)
//   - message       {string}  The patient's raw message text
//   - source        {string}  Channel: "whatsapp" | "instagram" | "website"
//
// @returns {Promise<{ reply: string, intent: string }>}
// ---------------------------------------------------------------------------
async function processLead(payload) {
  const { patient_name, patient_phone, message, source } = payload;

  console.log(`\n[core] Processing lead from ${source} — ${patient_name} (${patient_phone})`);
  console.log(`[core] Message: "${message}"`);

  // 1. Call Claude
  const rawResponse = await callClaude(message, patient_name);
  console.log(`[core] Raw Claude response: ${rawResponse}`);

  // 2. Parse intent and reply
  const { reply, intent } = parseClaudeResponse(rawResponse);
  console.log(`[core] Intent: ${intent}`);
  console.log(`[core] Reply:  ${reply}`);

  // 3. Build lead record
  const record = {
    timestamp:     new Date().toISOString(),
    source,
    patient_name,
    patient_phone,
    message,
    intent,
    reply,
  };

  // 4. Log to leads.json
  await logLead(record);

  return { reply, intent };
}

module.exports = { processLead };
