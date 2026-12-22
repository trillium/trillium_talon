# The values live in the git-ignored trillium/info_private.json (see trillium/private_info.py).
info first name:
    user.insert_private_info("first_name")

info last name:
    user.insert_private_info("last_name")

info (full name | name full):
    user.insert_private_info("full_name")

info (email hats | hats email):
    user.insert_private_info("email_hats")

info (email massage | massage email):
    user.insert_private_info("email_massage")

info website:
    user.insert_private_info("website")

info (address haze | haze address | billing address | address billing):
    user.insert_private_info("address_haze")

info (address home address | home address address):
    user.insert_private_info("address_home_address")

info (address billing zip | billing address zip):
    user.insert_private_info("address_billing_zip")

info zip:
    user.insert_private_info("zip")

info (address home zip | home address zip):
    user.insert_private_info("address_home_zip")
