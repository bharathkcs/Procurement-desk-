# Offline evaluation

Same harness as `make eval`, with every non-loopback connection and DNS lookup blocked.

- Evaluation exit code: 0
- Outbound connection attempts: 0
- Cloud vs local comparison: not applicable (no LLM in this release; every model is local scikit-learn/NumPy).
