"""Custom exception handler for consistent error responses."""
from rest_framework.views import exception_handler
from rest_framework.response import Response
from rest_framework import status


def custom_exception_handler(exc, context):
    response = exception_handler(exc, context)

    if response is not None:
        # Standardize error format
        response.data = {
            "error": str(exc) if response.status_code >= 500 else response.data,
            "status_code": response.status_code,
        }

    return response
