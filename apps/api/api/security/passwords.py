import secrets
import string
import unicodedata

from django.core.exceptions import ValidationError


class CharacterTypesValidator:
    def validate(self, password, user=None):
        if not (any(c.isupper() for c in password)
                and any(c.islower() for c in password)
                and any(c.isdecimal() for c in password)
                and any(unicodedata.category(c)[0] in "PS" for c in password)):
            raise ValidationError(self.get_help_text(), code="password_character_types")

    def get_help_text(self):
        return "Include an uppercase letter, a lowercase letter, a number and a special character."


def generate_seed_password():
    alphabet = string.ascii_letters + string.digits + "-_"
    validator = CharacterTypesValidator()
    while True:
        password = "".join(secrets.choice(alphabet) for _ in range(24))
        try:
            validator.validate(password)
        except ValidationError:
            continue
        return password
