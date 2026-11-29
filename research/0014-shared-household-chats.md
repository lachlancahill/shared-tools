# 0014 — One household's conversations and projects

- Date: 2026-11-29
- Status: accepted

Both members of a household app can pick up every conversation. Putting only some chats in
a shared project would lose that existing behaviour. `AppConfig.shared_chats` uses one
storage owner for all its chats and the parent of its projects, behind the app's IAP
membership check. Personal apps keep their ordinary user-id queries, and shared apps use
those same indexed queries with a reserved owner key. Unmigrated or unowned documents
do not become readable just because a deployment turns sharing on.

Who started a conversation is `created_by`; who sends a turn, supplies the profile, runs
tools and incurs the spend is the signed-in person. Never turn the shared storage key into
a Flask-Login identity or use it for the usage ledger.
