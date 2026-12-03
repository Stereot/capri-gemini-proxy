# capri-gemini-proxy

A small local proxy (Python, standard library only) that sits between a desktop voice assistant
([Capri Desktop](https://github.com/nunezValen/CapriDesktop), third-party, MIT) and the Gemini
OpenAI-compatible API, to cut response latency and absorb API incompatibilities.

> This repo contains **only the proxy and the tray launcher**. The assistant app is not mine and is not included.

## Why

Speaking Portuguese to the assistant and hearing answers in English took about **25 s** per turn
with a local 7B LLM. Measuring showed the bottleneck was **prompt size, not generation**, so I moved
the LLM to a cloud API and put a proxy in front of it. Estimated result: **~10-12 s** per turn
(Whisper on GPU ~2-3 s, Gemini ~3.5 s, TTS 4-8 s is the new bottleneck).

## What the proxy does

- Drops parameters the model rejects (`presence_penalty`, `frequency_penalty`).
- Asks for low reasoning effort and guarantees room for the answer (`max_tokens`).
- **Model fallback**: if the requested model fails (429, 503, 404, timeout), tries other Flash models the key can use.
  On first call it probes candidates in the background with an 8-token request to learn which ones really answer, and how fast.
- **20 s timeout** per answer (two newer models used to hang for 120-138 s and stall everything).
- Cooldowns per failure type, so a bad model is skipped for a while.
- Stores no key: it only forwards the headers the client sends.
- Optional logging (`LOGGING = True`): writes `calls.log` and `last_main_request.json` (these contain conversation text, so they are off by default and git-ignored).

## Run

```
python gemini_proxy.py          # listens on 127.0.0.1:8787
```

Point the app's "cloud" provider to `http://127.0.0.1:8787/v1beta/openai`, and paste your Gemini key
**inside the app** (never in a file). On Windows, `abrir-proxy.vbs` opens `proxy-tray.ps1`,
a tray icon that starts the proxy, shows green/red status, and shows or hides the log.

## Notes

Written with the help of an AI coding agent under my direction; I made the decisions and measured the results.
