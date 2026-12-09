# Process Log

## AI tools used

I used AI throughout this project, and I want to be specific about where. I used it to brainstorm and finalise the idea, which became Migration Copilot. I used it to scaffold the project structure and to automate repetitive and boilerplate work.

## Narrative

One place I overruled the AI: Claude Code twice committed work while the tests were failing, because a README check had stale line numbers. I caught this in its reports, had it fix the checks, and made commits depend on a clean test run.

I also changed my attack scoring after seeing results. I rescored from the saved outputs, kept the old verdicts, and disclosed the change.

## AI generated code attribution

It helped me understand the codebase as it grew, and it implemented several difficult functions and wrote the tests. I set the high level architecture and decisions myself, and Claude Code wrote most of the code from prompts that I reviewed.

## Verification

I did not accept output on trust. I confirmed that all 488 tests passed, that the code ran as intended against a real Postgres sandbox, and that the architecture matched the design: a fixed graph, a separate privileged apply role, and a human approval step. I ran the full evaluation and the adversarial attacks myself and reported the results as they came out, including the weak ones.

## Lessons

The main thing I learned is that a sandbox proves SQL runs, not that it matches what a person meant. That is why a human approves on evidence.
