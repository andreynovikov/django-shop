from django.urls import path

from . import views


app_name = 'yookassa'

urlpatterns = [
    path('callback/', views.callback),
    path('receipt/<int:order_id>/', views.receipt, name='receipt')
]
