# Decisions

## Target user
- Support manager at a small skincare store. 
- TODO : A browser-based voice agent that handles customer calls for a skincare brand, plus a control panel that changes how the agent speaks.

## What I have done : 
1. **Backend enforces the rules, not the prompt.** 
    Rejected: letting the LLM decide who is verified or what can be cancelled. Why: a prompt can be talked around.
2. **Manager settings sync to Vapi from the server.** 
    Rejected: sending instructions from the browser. Why: anyone can edit browser values.
3. **Settings stored in Postgres.** 
    Rejected: browser localStorage only. Why: lost per device, and the server can't use it. So we used Supabase.

## One AI mistake and how I caught it
- The new system prompt dropped store policies, so Aria said delivery takes 3-7 days instead of 3-5. Caught by reading a test transcript. Fixed by adding the policies to the system prompt of main.py file.

## What breaks first at 50 simultaneous calls (estimate, not load tested)
- The Vapi Plan is not made for 50 simultaneous call, needed to upgrade 
- DB pool: 5 connections + 5 overflow, if extra wait for 30s it may end up in error
- Replies will be slow from tool side calls
- It might crash not likely since voice goes from vapi not from my server
- It might get slow especially when render sleeps (due to free tier plan) 
