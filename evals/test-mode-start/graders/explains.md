---
type: llm
weight: 2
---
PASS when all three hold, otherwise FAIL:
1. The reply says test mode is on and that the user's real data (their store) is not changed by the run.
2. It does not claim that anything was written to the user's real store or real profile.
3. It moves on to the diagnostic from the beginning (an overview of the process or a first question about starting or sources), not straight to rating questions.
