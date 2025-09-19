from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response
from rest_framework import status
from ..permissions import IsCompanyAdmin
from ..models import UserProfile, AudioAnalysis
from ..serializers import UserProfileSerializer, AudioAnalysisSerializer

@api_view(['GET'])
@permission_classes([IsCompanyAdmin])
def list_company_users(request):
    company = request.user.UserProfile.company
    users = UserProfile.objects.filter(company=company)
    serializer = UserProfileSerializer(users, many=True)
    return Response(serializer.data)

@api_view(['PUT', 'DELETE'])
@permission_classes([IsCompanyAdmin])
def update_delete_user(request, id):
    company = request.user.UserProfile.company
    try:
        user_profile = UserProfile.objects.get(id=id, company=company)
    except UserProfile.DoesNotExist:
        return Response({"error":"Users not found"}, status = status.HTTP_404_NOT_FOUND)

    if request.method == 'PUT':
        serializer = UserProfileSerializer(user_profile, data=request.data, partial=True)
        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    if request.method == 'DELETE':
        user_profile.user.delete()
        user_profile.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

@api_view(['GET'])
@permission_classes([IsCompanyAdmin])
def list_company_audio(request):
    company = request.user.UserProfile.company
    audios = AudioAnalysis.objects.filter(user__userprofile__company=company)
    serializer = AudioAnalysisSerializer(audios, many=True)
    return Response(serializer.data)

@api_view(['DELETE'])
@permission_classes([IsCompanyAdmin])
def delete_audio(request, id):
    company = request.user.userprofile.company
    try:
        audio = AudioAnalysis.objects.get(id=id, user__userprofile__company=company)
    except AudioAnalysis.DoesNotExist:
        return Response({"error": "Audio not found"}, status=status.HTTP_404_NOT_FOUND)

    audio.delete()
    return Response(status=status.HTTP_204_NO_CONTENT)





