# Bounded two-model review: CUDA functional smoke

Existing local Gemma 4 E2B Q4_K_M and NVIDIA Nemotron 3 Nano 4B Q8_0,
stock llama.cpp v1.1.1, CUDA, two loopback endpoints, 4096 context,
reasoning disabled. No model download or cloud request. Synthetic
two-action catalogue from the evidence graph fixture. Both models
individually selected review_observed_failure; both orders of the
two-model review returned that unanimous action, validated against
fresh graph and catalogue. Source DB hash unchanged.

| Mode | Seconds | Reported total tokens | Status |
|---|---:|---:|---|
| Gemma only | .492 | 111 | validated |
| Nemotron only | .162 | 107 | validated |
| Gemma then Nemotron | .267 | 221 | validated |
| Nemotron then Gemma | .238 | 221 | validated |

Single observations, possible warmup/prompt caching effects. Not a
quality benchmark or evidence of statistical independence. No execution,
writes or external tool calls. Cloud contracts tested via mock transport
only; no credentials or real API calls. Script expects the explicit
aliases seo-consensus-gemma:18089 and seo-consensus-nemotron:18091.
