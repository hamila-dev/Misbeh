# 0001: Main choices for Q1

**Context.** Misbeh writes about a person from what they say. The worst mistake is to save something they did not say or did not agree to.

| Choice | Instead of | Why | Cost |
|---|---|---|---|
| A quote for every fact, checked in code | Trusting the model | It can't slip in a skill the user never mentioned | Facts are lost when a weak model misquotes |
| Gap detector in plain code | Asking the model "is it complete?" | Predictable, free and easy to test | It only knows three kinds of gap |
| Approval names a draft version | Approving "the draft" | Two open tabs can't approve a text nobody read | The website must send the version |
| The model runs outside database transactions | One long transaction | Slow answers don't hold database connections | A short lock on each conversation |
| Re-read the whole conversation for each message | Storing facts step by step | Corrections ("actually, I changed jobs") just work | More tokens, so conversations have a maximum length |
| Limits in PostgreSQL | Redis | One service less to run | One extra write per message |
| JSON mode and our own validation | One provider's strict schema mode | Works with every OpenAI-compatible API | Sometimes a second call to correct an answer |
| Tokens, time and outcome in the logs, never text | Full conversation traces | Conversations are personal data | Harder to debug one bad answer; add it to the evals instead |
| asyncpg | psycopg | Works with the default event loop on Windows | None for us |
| No LangGraph yet | Using it from day one | Q1 is one straight path | It comes with Q3, when there are real branches |
