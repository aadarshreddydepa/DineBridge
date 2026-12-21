from datetime import time

from rest_framework import serializers

GAMES = ["PAIRS", "QUICK_QUIZ", "QUIZ_DUEL", "FOUR_IN_A_ROW"]


def _clock_time(value):
    try:
        if len(value) != 5:
            raise ValueError
        time.fromisoformat(value)
    except ValueError as exc:
        raise serializers.ValidationError("Times are written HH:MM.") from exc
    return value


class QuietWindowInput(serializers.Serializer):
    days = serializers.ListField(child=serializers.IntegerField(min_value=1, max_value=7), min_length=1, max_length=7)
    # "from" is a Python keyword: the fields are declared in get_fields.
    def get_fields(self):
        fields = super().get_fields()
        fields["from"] = serializers.CharField(validators=[_clock_time])
        fields["to"] = serializers.CharField(validators=[_clock_time])
        return fields

    def validate(self, data):
        if data["from"] == data["to"]:
            raise serializers.ValidationError("A quiet window needs two different times.")
        data["days"] = sorted(set(data["days"]))
        return data


class GamesSettingsInput(serializers.Serializer):
    enabled = serializers.BooleanField(required=False)
    versus_enabled = serializers.BooleanField(required=False)
    games = serializers.ListField(child=serializers.ChoiceField(choices=GAMES), required=False, max_length=4)
    quiet_hours = QuietWindowInput(many=True, required=False, max_length=6)
    pause_minutes = serializers.ChoiceField(choices=[0, 30, 60], required=False)
    expected_version = serializers.IntegerField(min_value=1, required=False)

    def validate_games(self, value):
        return [game for game in GAMES if game in value]
