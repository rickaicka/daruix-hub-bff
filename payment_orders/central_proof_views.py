"""Authenticated access; uploaded documents are never publicly served."""
from django.db import DatabaseError
from django.http import FileResponse
from rest_framework import serializers
from rest_framework.exceptions import ValidationError
from rest_framework.parsers import MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .central_ledger_proofs import (
    MAX_ATTACHMENT_ID, ProofUploadInput, ProofVoidInput, void_proof, download_proof, list_proofs, require_proof_read,
    require_proof_upload, upload_proof,
)
from .central_ledger_write import CentralUnavailable
from .views import require_role


class ProofQuery(serializers.Serializer):
    after_id = serializers.IntegerField(default=0, min_value=0, max_value=MAX_ATTACHMENT_ID)
    limit = serializers.IntegerField(default=100, min_value=1, max_value=200)


class CentralProofListView(APIView):
    permission_classes = [IsAuthenticated]
    http_method_names = ['get', 'post', 'head', 'options']
    parser_classes = [MultiPartParser]

    def get(self, request, codconta):
        role = require_role(request)
        require_proof_read()
        query = ProofQuery(data=request.query_params)
        if any(key not in query.fields and key != 'format' for key in request.query_params):
            raise ValidationError('Filtro de comprovante inválido.')
        if any(len(request.query_params.getlist(key)) != 1 for key in request.query_params):
            raise ValidationError('Filtro duplicado.')
        query.is_valid(raise_exception=True)
        try:
            return Response(list_proofs(role, codconta, **query.validated_data), headers={'Cache-Control': 'private, no-store'})
        except DatabaseError:
            raise CentralUnavailable('Consulta de comprovante indisponível.') from None

    def post(self, request, codconta):
        require_role(request)
        require_proof_upload()
        if any(len(request.data.getlist(key)) != 1 for key in request.data):
            raise ValidationError('Envie um arquivo por solicitação, sem campos repetidos.')
        form = ProofUploadInput(data=request.data)
        form.is_valid(raise_exception=True)
        try:
            result = upload_proof(codconta, form.validated_data, request.user)
            return Response(result, status=200 if result['replayed'] else 201,
                            headers={'Cache-Control': 'private, no-store'})
        except DatabaseError:
            raise CentralUnavailable('Upload de comprovante indisponível.') from None


class CentralProofDownloadView(APIView):
    permission_classes = [IsAuthenticated]
    http_method_names = ['get', 'head', 'options']

    def get(self, request, codconta, attachment_id):
        role = require_role(request)
        try:
            info, stream = download_proof(role, codconta, attachment_id)
        except DatabaseError:
            raise CentralUnavailable('Download de comprovante indisponível.') from None
        # Force download from a protected route. No browser-inline rendering
        # of untrusted PDFs or historical files, and no public URL/key.
        response = FileResponse(stream, as_attachment=True, filename=info['filename'],
                                content_type='application/octet-stream')
        response['Cache-Control'] = 'private, no-store'
        response['X-Content-Type-Options'] = 'nosniff'
        return response


class CentralProofVoidView(APIView):
    permission_classes = [IsAuthenticated]
    http_method_names = ['post', 'options']

    def post(self, request, codconta, attachment_id):
        require_role(request)
        require_proof_upload()
        form = ProofVoidInput(data=request.data)
        form.is_valid(raise_exception=True)
        try:
            return Response(void_proof(codconta, attachment_id, form.validated_data, request.user),
                            headers={'Cache-Control': 'private, no-store'})
        except DatabaseError:
            raise CentralUnavailable('Invalidação de comprovante indisponível.') from None
