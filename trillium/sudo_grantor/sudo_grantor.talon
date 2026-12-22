# Sudo and keychain prompt grantor: save or forget the password it types.
# Save opens Apple's hidden-answer dialog and seals the password with this
# Mac's Secure Enclave; forget deletes the sealed password.
os: mac
-

grantor password save: user.sudo_grantor_password_save()
grantor password forget: user.sudo_grantor_password_forget()
