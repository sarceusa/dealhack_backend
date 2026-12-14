from django.contrib import admin
from django.urls import include, path

from dealhack import views

urlpatterns = [
    path('admin/', admin.site.urls),
    # No django.contrib.auth.urls: the app signs in and resets passwords through api/auth/... (SEC-01 pre-check).
    path('healthz/', views.healthz),
    path('references/', views.reference_list, name='reference_list'),
    path('references/<str:reference_id>/', views.reference_detail, name='reference_detail'),
    path('api/', include('api.urls')),
]
