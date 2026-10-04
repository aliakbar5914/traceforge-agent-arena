# Submission Summary

## Student

- **Full name:** Ali Akbar
- **Roll number:** i230697
- **Class / section:** F
- **University email:** [i230697@isb.nu.edu.pk](mailto:i230697@isb.nu.edu.pk)
- **GitHub username:** aliakbar5914

## Project

- **Agent name:** TraceForge AI
- **Domain:** Support-ticket triage for fictional IT security tickets
- **GitHub repository URL:** https://github.com/aliakbar5914/traceforge-agent-arena
- **Final commit hash:** fb6b55595812edc447fa6587209ed632d43ab66e
- **Repository access:** Instructor invited, pending acceptance

## Deployment

- **Working agent interface:** https://traceforge-agent-arena.vercel.app/
- **Health endpoint (GET):** https://traceforge-agent-arena.vercel.app/health
- **Arena endpoint (POST):** https://traceforge-agent-arena.vercel.app/arena/run
- **Manifest endpoint (GET):** https://traceforge-agent-arena.vercel.app/arena/manifest
- **API documentation:** https://traceforge-agent-arena.vercel.app/docs
- **Hosting provider:** Vercel
- **Default model / provider:** gemini-3.5-flash-lite / Google Gemini
- **Other available models:** gemini-3.5-flash

## Demonstration

- **Example input:** "Ali Khan's account logged in at 3am yesterday from an unrecognized device. Please investigate."
- **Expected result:** The agent searches the fictional records, then provides a supported route, priority, next action, and evidence. The agent does not take real-world actions.
- **Cold-start / restart limitations:** Vercel may cold-start the service. Chat history is stored in memory and may be lost between serverless invocations or restarts. Reports saved under `/tmp` are temporary and do not persist across restarts.

## Evaluation Evidence

- **Public test results:** `evaluation/public_results.json`
