from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated, AllowAny
from rest_framework import status
from ..serializers import UserProfileSerializer, DepartmentSerializer
from ..models import UserProfile, Department

class UserProfileView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        profile, _ = UserProfile.objects.get_or_create(user=request.user)
        serializer = UserProfileSerializer(profile)
        return Response(serializer.data)
    
    def put(self, request):
        profile, _ = UserProfile.objects.get_or_create(user=request.user)
        serializer = UserProfileSerializer(profile, data=request.data, partial = True)
        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
    
class DepartmentView(APIView):
    permission_classes = [AllowAny]

    def get(self, request):
        department = Department.objects.filter(company_id=request.query_params.get('company_id'))
        serializer = DepartmentSerializer(department, many=True)
        return Response(serializer.data)
    
