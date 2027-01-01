# The connections receiver's Vault policy (sessions/connect.py), as the
# lab-infra repository's ansible role `vault` renders it for the business
# `bromigos` (task "Write the connections-receiver Vault policy"). Keep the
# two equal: tests/test_connect.py proves what this allows against a real
# Vault. Write, never read: no read, no list, and no metadata but the egress
# App's retire.

# Google Workspace: the sign-in the broker reads (create, update; delete is Disconnect).
path "secret/data/fleet/google/bromigos" {
  capabilities = ["create", "update", "delete"]
}

# Its further Google accounts (docs/google.md, "Several accounts"): one name
# below the default, never deeper and never another business's (`+` is one
# path segment; a prefix glob would reach google/bromigos-x). `patch`: who
# may use the account, one field, without reading the entry.
path "secret/data/fleet/google/bromigos/+" {
  capabilities = ["create", "update", "delete", "patch"]
}

# The business's own connection entries: its OAuth clients, its settings, its tokens.
path "secret/data/fleet/connect/bromigos/*" {
  capabilities = ["create", "update", "delete"]
}

# Its Claude accounts: one field at a time (JSON merge patch), never the whole entry.
path "secret/data/fleet/accounts/bromigos" {
  capabilities = ["patch"]
}

# Its admin system and product connections, and its Linear.
path "secret/data/fleet/admin/bromigos" {
  capabilities = ["create", "update", "delete"]
}
path "secret/data/fleet/admin/bromigos-*" {
  capabilities = ["create", "update", "delete"]
}
path "secret/data/fleet/linear/bromigos" {
  capabilities = ["create", "update", "delete"]
}

# The company's generated secrets (docs/connections.md, "Company setup"):
# made by this receiver's own code, written once, create only: no read, no
# update (so an entry that is there is never changed: Vault refuses the
# write), no patch, no list. Exactly two segments below `generated/` (`+` is
# one segment; `*` would reach any depth): the company and the secret's name.
path "secret/data/fleet/generated/+/+" {
  capabilities = ["create"]
}

# Retiring an egress App GitHub says is gone (docs/connections.md, "The
# egress App"): destroy its three entries, every version and the metadata,
# so a create-only write makes them again. The only metadata path and the
# only delete under generated/: never read, list or update.
path "secret/metadata/fleet/generated/+/github-app-*" {
  capabilities = ["delete"]
}

# Its own capabilities on a path: how company setup tells an entry that is
# there (Vault allows `create` on the path, so what it refused was an update)
# from a write the policy does not allow, and what `check` can say.
path "sys/capabilities-self" {
  capabilities = ["update"]
}
