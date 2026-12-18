from rest_framework import serializers


class AiInterpretRequestSerializer(serializers.Serializer):
    utterance = serializers.CharField(max_length=300, trim_whitespace=True)
    screen = serializers.ChoiceField(
        choices=[
            ("PRE_VOTING_LOGIN", "Pre-Voting Login"),
            ("DASHBOARD", "Voter Dashboard"),
            ("NA_BALLOT", "NA Ballot"),
            ("PA_BALLOT", "PA Ballot"),
            ("CONFIRMATION", "Confirmation"),
            ("FINAL_REVIEW", "Final Review"),
            ("RECEIPT", "Receipt"),
        ],
        default="PRE_VOTING_LOGIN",
    )
    language = serializers.ChoiceField(choices=[("en", "English"), ("ur", "Urdu")], default="ur")
    option_count = serializers.IntegerField(min_value=1, max_value=25, required=False, default=9)


class AiInterpretResponseSerializer(serializers.Serializer):
    action = serializers.CharField()
    payload = serializers.DictField()
    confidence = serializers.FloatField()
    tier = serializers.CharField()
    language = serializers.CharField()
    spoken_feedback_en = serializers.CharField()
    spoken_feedback_ur = serializers.CharField()


class AiConversationTurnSerializer(serializers.Serializer):
    role = serializers.ChoiceField(choices=[("user", "User"), ("assistant", "Assistant")])
    text = serializers.CharField(max_length=600, trim_whitespace=True)


class AiAssistantRequestSerializer(serializers.Serializer):
    question = serializers.CharField(max_length=400, trim_whitespace=True)
    language = serializers.ChoiceField(choices=[("en", "English"), ("ur", "Urdu")], default="ur")
    screen = serializers.ChoiceField(
        choices=[
            ("PRE_VOTING_LOGIN", "Pre-Voting Login"),
            ("DASHBOARD", "Voter Dashboard"),
            ("NA_BALLOT", "NA Ballot"),
            ("PA_BALLOT", "PA Ballot"),
            ("CONFIRMATION", "Confirmation"),
            ("FINAL_REVIEW", "Final Review"),
            ("RECEIPT", "Receipt"),
        ],
        required=False,
        default="PRE_VOTING_LOGIN",
    )
    history = AiConversationTurnSerializer(many=True, required=False, default=list)


class AiAssistantResponseSerializer(serializers.Serializer):
    reply = serializers.CharField()
    reply_en = serializers.CharField()
    reply_ur = serializers.CharField()
    topic_id = serializers.CharField()
    refused_partisan = serializers.BooleanField()
    grounded = serializers.BooleanField()
    provider = serializers.CharField()


class AiHealthResponseSerializer(serializers.Serializer):
    status = serializers.CharField()
    brain_provider = serializers.CharField()
    llm_provider = serializers.CharField()
    llm_fallback_provider = serializers.CharField()
    stt_provider = serializers.CharField()
    stt_enabled = serializers.BooleanField()
    fast_path_enabled = serializers.BooleanField()
    ballot_transcript_logging = serializers.BooleanField()
    supported_languages = serializers.ListField(child=serializers.CharField())


class AiUnifiedRouteRequestSerializer(serializers.Serializer):
    utterance = serializers.CharField(max_length=400, trim_whitespace=True)
    screen = serializers.ChoiceField(
        choices=[
            ("PRE_VOTING_LOGIN", "Pre-Voting Login"),
            ("DASHBOARD", "Voter Dashboard"),
            ("NA_BALLOT", "NA Ballot"),
            ("PA_BALLOT", "PA Ballot"),
            ("CONFIRMATION", "Confirmation"),
            ("FINAL_REVIEW", "Final Review"),
            ("RECEIPT", "Receipt"),
        ],
        default="PRE_VOTING_LOGIN",
    )
    language = serializers.ChoiceField(choices=[("en", "English"), ("ur", "Urdu")], default="ur")
    option_count = serializers.IntegerField(min_value=1, max_value=25, required=False, default=9)
    source = serializers.ChoiceField(
        choices=[("voice_command", "Voice Command"), ("chat_drawer", "Chat Drawer")],
        required=False,
        default="voice_command",
    )
    screen_state = serializers.DictField(required=False, default=dict)
    history = AiConversationTurnSerializer(many=True, required=False, default=list)


class AiUnifiedRouteResponseSerializer(serializers.Serializer):
    mode = serializers.ChoiceField(choices=[("ACTION", "Action"), ("ANSWER", "Answer"), ("CLARIFY", "Clarify")])
    action = serializers.CharField(allow_null=True)
    payload = serializers.DictField()
    reply = serializers.CharField()
    reply_en = serializers.CharField()
    reply_ur = serializers.CharField()
    confidence = serializers.FloatField()
    layer = serializers.CharField()
    topic_id = serializers.CharField(allow_blank=True)
    refused_partisan = serializers.BooleanField()
    grounded = serializers.BooleanField()
    language = serializers.CharField()


class AiSttTranscribeRequestSerializer(serializers.Serializer):
    audio = serializers.FileField()
    language = serializers.ChoiceField(choices=[("en", "English"), ("ur", "Urdu")], default="ur")


class AiSttTranscribeResponseSerializer(serializers.Serializer):
    transcript = serializers.CharField(allow_blank=True)
    language = serializers.CharField()
    provider = serializers.CharField()
