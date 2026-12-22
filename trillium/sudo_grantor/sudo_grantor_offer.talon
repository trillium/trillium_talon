# Active only while the grantor panel shows a prompt a password can answer.
# Each grant answers that one prompt once (see docs/sudo-grantor.md).
tag: user.sudo_grant_offer
-

prompt grant: user.sudo_grant()
prompt dismiss: user.sudo_grant_dismiss()
