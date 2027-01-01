from django.conf import settings
from django.urls import include, path

from rfq import views

urlpatterns = [
    path("rfqs", views.create_rfq),
    path("rfqs/<int:rfq_id>", views.show_rfq),
    path("rfqs/<int:rfq_id>/resend", views.resend_unconfirmed),
    path("quotes/<str:token>", views.submit_quote),
]

if settings.DEMO:
    urlpatterns.append(path("", include("rfq.demo")))
