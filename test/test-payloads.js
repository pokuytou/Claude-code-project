/**
 * test/test-payloads.js
 * Fires three sample payloads at the local webhook server and logs the results.
 * The server must already be running: node src/server.js
 *
 * Usage: node test/test-payloads.js
 */

require("dotenv").config({ path: require("path").join(__dirname, "..", ".env") });

const http = require("http");

const WEBHOOK_URL = `http://localhost:${process.env.PORT || 3000}/webhook`;

// ---------------------------------------------------------------------------
// Sample payloads — one per channel
// ---------------------------------------------------------------------------
const TEST_PAYLOADS = [
  {
    label: "WhatsApp — teeth cleaning inquiry",
    payload: {
      patient_name:  "Ahmed",
      patient_phone: "971501234567",
      message:       "Hi I need a teeth cleaning, how much does it cost?",
      source:        "whatsapp",
    },
  },
  {
    label: "Instagram — ready to book",
    payload: {
      patient_name:  "Sara",
      patient_phone: "971509876543",
      message:       "I saw your post about teeth whitening. I'd like to book an appointment this week.",
      source:        "instagram",
    },
  },
  {
    label: "Website — off-topic / unqualified",
    payload: {
      patient_name:  "Test User",
      patient_phone: "971500000000",
      message:       "Do you guys sell toothpaste? Also can you recommend a plumber?",
      source:        "website",
    },
  },
];

// ---------------------------------------------------------------------------
// sendPayload
// Posts a single payload to the webhook and returns the parsed JSON response.
// ---------------------------------------------------------------------------
function sendPayload(payload) {
  return new Promise((resolve, reject) => {
    const body = JSON.stringify(payload);

    const options = {
      hostname: "localhost",
      port:     process.env.PORT || 3000,
      path:     "/webhook",
      method:   "POST",
      headers:  {
        "Content-Type":   "application/json",
        "Content-Length": Buffer.byteLength(body),
      },
    };

    const req = http.request(options, (res) => {
      let data = "";
      res.on("data", (chunk) => { data += chunk; });
      res.on("end", () => {
        try {
          resolve({ statusCode: res.statusCode, body: JSON.parse(data) });
        } catch {
          resolve({ statusCode: res.statusCode, body: data });
        }
      });
    });

    req.on("error", reject);
    req.write(body);
    req.end();
  });
}

// ---------------------------------------------------------------------------
// runTests
// Iterates over all test payloads sequentially (to keep server logs readable)
// ---------------------------------------------------------------------------
async function runTests() {
  console.log("\n========================================");
  console.log("  Utopyaai Lead Capture — Test Runner");
  console.log("========================================\n");

  for (let i = 0; i < TEST_PAYLOADS.length; i++) {
    const { label, payload } = TEST_PAYLOADS[i];

    console.log(`\nTest ${i + 1} of ${TEST_PAYLOADS.length}: ${label}`);
    console.log("─".repeat(50));
    console.log("Request payload:");
    console.log(JSON.stringify(payload, null, 2));

    try {
      const result = await sendPayload(payload);

      console.log(`\nHTTP Status: ${result.statusCode}`);
      console.log("Response:");
      console.log(JSON.stringify(result.body, null, 2));

      if (result.body.intent) {
        const intentEmoji = {
          ready_to_book: "BOOK",
          wants_info:    "INFO",
          unqualified:   "SKIP",
        }[result.body.intent] || "???";

        console.log(`\n → Intent detected: [${intentEmoji}] ${result.body.intent}`);
      }

    } catch (err) {
      console.error(`\n ERROR: Could not reach the server.`);
      console.error(` Make sure the server is running: node src/server.js`);
      console.error(` Details: ${err.message}`);
      process.exit(1);
    }

    console.log("\n" + "=".repeat(50));

    // Small delay between requests so server logs stay readable
    if (i < TEST_PAYLOADS.length - 1) {
      await new Promise((r) => setTimeout(r, 1000));
    }
  }

  console.log("\nAll tests complete. Check leads.json for the logged records.\n");
}

runTests();
