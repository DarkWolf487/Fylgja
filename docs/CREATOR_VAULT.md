# Creator Vault

The Vault is a protected local document subsystem. It starts empty and does not invent
governing documents.

Supported operations:

- configure/lock/unlock local authorization
- create text documents
- import text documents
- edit and save
- rename
- delete
- designate one or more governing documents
- verify revisions and integrity

The expected future document `The Creators Wishes.txt` is supported as a normal
text file name. No content is created for it automatically.

Authorized operations require the Vault to be unlocked. Symlinks and traversal names
are rejected. Legitimate saves create a revision and SHA-256 metadata. External edits
are reported as integrity failures.
