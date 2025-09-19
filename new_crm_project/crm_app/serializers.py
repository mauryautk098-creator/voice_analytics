from rest_framework import serializers
from django.contrib.auth.models import User
from .models import UserProfile, AudioAnalysis
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer
from django.contrib.auth import authenticate

class CustomTokenObtainPairSerializer(TokenObtainPairSerializer):
    username_field = 'email'

    def validate(self, attrs):
        credentials = {
            'email': attrs.get('email'),
            'password': attrs.get('password')
        }

        user = authenticate(email=credentials['email'], password=credentials['password'])

        if user is None:
            raise serializers.ValidationError("Invalid email or password")

        data = super().validate(attrs)
        return data


class UserSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ['id', 'email', 'first_name', 'last_name']

class UserProfileSerializer(serializers.ModelSerializer):
    user = UserSerializer()

    class Meta:
        model = UserProfile
        fields = [
            'id',
            'user',
            'designation',
            'profile_photo',
            'role',
            'company',
            'dob',
            'doj',
        ]

    def update(self, instance, validated_data):
        user_data = validated_data.pop('user', {})
        user = instance.user
        for attr, value in user_data.items():
            setattr(user, attr, value)
        user.save()
        return super().update(instance, validated_data)

class AudioAnalysisSerializer(serializers.ModelSerializer):
    class Meta:
        model = AudioAnalysis
        fields = [
            'id',
            'user',
            'audio_file',
            'transcription',
            'language',
            'sentiment_score',
            'quality_score',
            'compliance_score',
            'created_at',
        ]
        read_only_fields = ['user', 'created_at']
