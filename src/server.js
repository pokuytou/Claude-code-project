/**
 * server.js
 * Express webhook server that simulates the Make.com Core scenario endpoint.
 * Accepts POST /webhook with a standardised patient payload and runs the
 * full lead-capture pipeline (Claude → intent → log).
 *
 * Usage: node src/server.js
 */

require("dotenv").config(); // Load ANTHROPIC_API_KEY from .env

const express      = require("express");
const { processLead } = require("./core");

const app  = express();
const PORT = process.env.PORT || 3000;

// Parse incoming JSON bodies
app.use(express.json());

// ---------------------------------------------------------------------------
// POST /webhook
// Main entry point. Expects the standardised payload:
//   { patient_name, patient_phone, message, source }
// ---------------------------------------------------------------------------
app.post("/webhook", async (req, res) => {
  const payload = req.body;

  // --- Basic input validation ---
  const required = ["patient_name", "patient_phone", "message", "source"];
  const missing  = required.filter((field) => !payload[field]);

  if (missing.length > 0) {
    return res.status(400).json({
      error:   "Missing required fields",
      missing,
    });
  }

  const validSources = ["whatsapp", "instagram", "website"];
  if (!validSources.includes(payload.source)) {
    return res.status(400).json({
      error:          "Invalid source",
      allowed_values: validSources,
    });
  }

  try {
    // Run the core pipeline
    const { reply, intent } = await processLead(payload);

    // Return the result — Make.com would use this to send the reply back
    return res.status(200).json({
      status:  "ok",
      intent,
      reply,
    });

  } catch (err) {
    console.error("[server] Unhandled error:", err);
    return res.status(500).json({
      error:   "Internal server error",
      message: err.message,
    });
  }
});

// ---------------------------------------------------------------------------
// GET /health — quick sanity check
// ---------------------------------------------------------------------------
app.get("/health", (_req, res) => {
  res.json({ status: "ok", service: "utopyaai-lead-capture", timestamp: new Date().toISOString() });
});

// ---------------------------------------------------------------------------
// Start server
// ---------------------------------------------------------------------------
app.listen(PORT, () => {
  console.log(`\n Utopyaai Lead Capture Server`);
  console.log(`-----------------------------------`);
  console.log(` Listening on http://localhost:${PORT}`);
  console.log(` Webhook endpoint: POST /webhook`);
  console.log(` Health check:     GET  /health`);
  console.log(`-----------------------------------\n`);
});
