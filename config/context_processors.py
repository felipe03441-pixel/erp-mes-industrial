from django.conf import settings


def company_context(request):
    return {
        "COMPANY_NAME": getattr(settings, "COMPANY_NAME", "ERP / MES Industrial"),
    }