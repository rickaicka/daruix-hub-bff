# Etapa 3A — Consulta central isolada, somente leitura

Nova fonte: `financeiro."T_LANÇAMENTOS"`, sem Access, Bridge, espelho de
consolidacao ou uniao com PaymentOrder. Nenhum INSERT/UPDATE/DELETE,
nova tabela, model gravavel ou migration nesta etapa. O adaptador SQL
explicito preserva os identificadores legados, tipos e valores; a futura
gravacao sera integrada separadamente com os eventos e alocacoes de NF.

## Ativacao exclusiva de desenvolvimento

`PAYMENT_ORDER_CENTRAL_READ_ENABLED=true` habilita somente os novos endpoints.
O padrao e false. Os endpoints existentes, inclusive listagens de OPs,
criacao, aprovacao e rastreamento fiscal, continuam inalterados. Nao use
este preview como cutover operacional: enquanto ainda houver escritores
no Access e nos modelos antigos, a tabela central local pode ficar desatualizada.
Nenhuma sincronizacao historica nem fallback por Access foi criada.

## Contrato para o futuro MFE

* GET /api/payment-orders/central/ — items, next_after_id, read_only e source.
  Paginacao por CODCONTA crescente com after_id (padrao 0), limit (padrao 100,
  maximo 200). O cursor e o ultimo CODCONTA visivel se houver outra pagina.
* GET /api/payment-orders/central/{CODCONTA}/ — detalhe no mesmo formato
  de item. Nao utiliza o id interno de PaymentOrder.
* Filtros opcionais: pc, kind, status (statusD original) e search literal
  por CODCONTA, PC, descricao, OC, numero de NF, fornecedor, favorecido e
  centro. Parametros validados; sem filtro origin LEGACY/HUB.
* Somente TIPO D e dataDeEmissao >= 2020-01-01. Os outros 193 registros
  continuam armazenados, mas nao sao OPs do contrato de consulta.
* origin CENTRAL, source_id = CODCONTA, pc/kind normalizados, read_only=true,
  attachment_count e data com campos autorizados. Valores monetarios
  Decimal serializados em string com quatro casas. Datas civis sem fuso
  inventado. AUT, statusD, cancelada etc. sao preservados sem inferir
  aprovacao ou saldo; notaFiscalID e notaFiscalNumero legados sao referencias,
  nao vinculacao automatica a FiscalInvoice ou a PaymentInvoiceAllocation.
* As permissoes existentes por perfil, tipo e PC sao aplicadas no SQL antes
  da paginacao. ADMINISTRADOR ve tipos/PCs nao classificados; RH nao ve PCs
  administrativos ou fora do padrao. A consulta individual responde 404
  para OP nao visivel. Sem permissao de acesso ao modulo: 403.
* Dados bancarios/Pix, salarios, OBS/ref, nomes de arquivo e storage_key
  nao sao retornados. Somente contagem de comprovantes; download requer
  API privada autorizada futura. Falha no PostgreSQL retorna 503, nao
  consulta outra fonte.

## Verificacao

Rodar os testes dos dois modulos apos reconstruir a imagem. O flag pode
ser ativado apenas no container descartavel de teste para consultar a
tabela local sem recriar o BFF operacional:

    docker compose -f docker-compose.local.yml run --rm --no-deps -T -e PAYMENT_ORDER_CENTRAL_READ_ENABLED=true --entrypoint python bff manage.py shell

Na shell, use o adaptador com o perfil ADMINISTRADOR para conferir o contrato,
sem imprimir registros financeiros pessoais no terminal compartilhado.
A validacao de autenticacao/roles no endpoint e coberta pelos testes Django.
Nao habilitar na main/infra de producao. Ainda nao ha cutover de leitura/gravação,
geracao de novas OPs, relacoes de alocacao ou mudanca no Bridge.
