# Typed contextual review: negative priority diagnostic

Real Gemma 4 E2B Q4_K_M and NVIDIA Nemotron 3 Nano 4B Q8_0,
llama.cpp v1.1.1 CUDA, reasoning disabled. One synthetic two-action
catalogue, four arrangements (each model alone and both orders).

Initial contextual JSON-object transport: 1/4 valid; Nemotron emitted
an extra evidence key, rejected by the unchanged closed response
validator. Local JSON Schema and explicit exact-key instruction:
4/4 valid response shape. All contextual arrangements selected the
resolution-review action while omitting the current-failure action.
The legacy narrow selector selected the current-failure action 4/4.
This is a negative observation for priority quality, not an improvement.
Added deterministic priority-gap check without changing selection
or accepting extra fields. Final smoke:

| Mode | Valid shape | Strict success | Priority gap |
|---|---:|---:|---:|
| Legacy | 4/4 | 4/4 | not evaluated |
| Typed context | 4/4 | 0/4 | 4/4 |

Strict exit 5 retains the diagnostic selection; nothing is executed.
Source DB unchanged in all three stages. No cloud calls or charges.
All reports retained, including earlier failed attempt. Final script
requires aliases seo-context-gemma:18089 and seo-context-nemotron:18091.
Earlier reports/scripts describe intermediate code, not the final
module digest. Single synthetic fixture, no independently labelled
quality comparison, statistical independence or promotion claim.
