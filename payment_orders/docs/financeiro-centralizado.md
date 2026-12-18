# Financeiro centralizado — etapa 1 (Alternativa C)

## Escopo

Esta migration cria apenas a estrutura PostgreSQL. **Nao muda a leitura ou escrita
das OPs atuais, nao importa registros do Access, nao grava em nenhum arquivo
ACCDB e nao disponibiliza a tabela por API/ODBC.** A consolidacao atual e os
models operacionais continuam funcionando como antes.

Aplicar inicialmente apenas no banco de desenvolvimento local `sgo-daruix-web`,
apos backup verificado. A estrutura nova exige PostgreSQL, como o ambiente do Hub.
Nao implantar em homologacao/producao antes da revisao e dos testes de ODBC.
Nunca vincular um frontend de producao a esta tabela ainda vazia.

## Contrato de armazenamento

* `financeiro."T_LANÇAMENTOS"`: 80 campos escalares, mantendo ordem, nomes,
  tamanhos e tipos equivalentes aos do Access. O 81o campo, `comprovante`, e
  substituido pela tabela de anexos.
* `"CODCONTA"`: **integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY**. Capacidade
  compativel com o LONG do Access. Nenhum cliente deve gerar o proximo numero.
  Na importacao historica sera necessario usar `OVERRIDING SYSTEM VALUE`, validar
  todas as chaves e reposicionar a sequencia acima do maior CODCONTA real, em
  janela exclusiva de migracao. Esta etapa ainda nao realiza essas operacoes.
* Access Currency: `numeric(19,4)`; preservar valores com quatro casas.
  LONG/INT: integer/smallint; DOUBLE: double precision; Yes/No: boolean.
  Text/Memo: varchar com os tamanhos do inventario e text. Access Date/Time:
  timestamp without time zone; manter o horario civil original, sem reinterpretar
  como UTC durante a importacao. O default de `dataDeEmissao` usa America/Sao_Paulo.
* O inventario declara `pagador` e `VENCIMENTO` obrigatorios. O preflight
  da copia real confirmou pagadores historicos nulos; a migration 0009 permite
  NULL em `pagador` para preservar o historico sem inventar valores.
  `VENCIMENTO` continua NOT NULL. A obrigatoriedade do pagador para novas OPs
  sera garantida na etapa de cutover, antes de habilitar gravacao operacional.
  Os defaults explicitos foram reproduzidos. Regras adicionais de texto, listas de status, colacao,
  vinculos logicos e dados historicos fora das regras serao analisados no preflight
  da importacao; nao normalizar ou excluir valores automaticamente.
* PK e oito indices auxiliares preservam os indices escalares sem redundancia.
  O indice separado da PK sobre CODCONTA era redundante. O indice interno de
  anexos do Access nao se aplica ao novo modelo.
* `financeiro.payment_order_attachments`: N anexos por CODCONTA. Guarda metadados,
  chave de armazenamento privado e hash SHA-256; nao guarda os PDFs nesta etapa.
  A FK protege o lancamento contra exclusao enquanto houver anexos.
  A API de anexos, autorizacao, confirmacao de integridade e a extracao dos PDFs
  serao implementadas em outra etapa. `created_at` e o instante de registro
  do metadado, nao uma data historica inferida.
* O schema e as tabelas novas ficam sob o usuario da migration, sem permissoes
  para PUBLIC. Nao criar roles de ODBC nem expor a porta 5432 publicamente.
  Configurar uma conta dedicada de privilegios minimos quando estivermos
  prontos para o teste com uma copia isolada do Access.

O SQL versionado e intencional: permite reproduzir os identificadores do
Access sem converter nomes ou simplificar tipos. Nao ha novo model Django
gravando na tabela ainda; o futuro adaptador deve mapear explicitamente
a tabela e a semantica de datas, sem criar um segundo livro de lancamentos.

## Validacao local

A partir da branch feature/financeiro-centralizado:

    docker compose -f docker-compose.local.yml build bff
    docker compose -f docker-compose.local.yml run --rm --no-deps --entrypoint python bff manage.py migrate payment_orders --plan
    docker compose -f docker-compose.local.yml run --rm --no-deps --entrypoint python bff manage.py test payment_orders.tests.test_central_financial_ledger --noinput

O entrypoint do BFF executa migrations por padrao. Os comandos acima substituem
esse entrypoint no container descartavel, para nao aplicar a migration no
banco de desenvolvimento antes dos testes. Testes executam em banco de teste
do Django; usam somente registros ficticios.

Depois da aprovacao, executar a migration no banco local e recriar o BFF:

    docker compose -f docker-compose.local.yml run --rm --no-deps --entrypoint python bff manage.py migrate payment_orders
    docker compose -f docker-compose.local.yml up -d --force-recreate bff

Conferir a existencia e quantidade de colunas antes de qualquer importacao:

    docker exec daruix-hub-bff-local python manage.py shell -c "from django.db import connection; c=connection.cursor(); c.execute('SELECT count(*) FROM information_schema.columns WHERE table_schema=%s AND table_name=%s', ['financeiro','T_LANÇAMENTOS']); print(c.fetchone()); c.close()"

Resultado esperado: (80,). A tabela deve permanecer sem registros nesta fase.
Nao importar dados reais nem criar OPs operacionais na tabela ate migrar o
historico inteiro e posicionar a sequencia corretamente.

## Rollback protegido

O rollback da migration 0009 falha se houver pagadores nulos; nenhum dado e corrigido ou apagado.
O rollback da migration 0008 e permitido apenas se as duas tabelas estiverem
vazias. Ele obtem locks exclusivos, verifica a existencia de dados e remove
os objetos sem CASCADE dentro da transacao. Se ja houver lancamentos ou anexos,
a migracao reversa falha deliberadamente. Nao tentar contornar a protecao;
planejar um rollback de dados e verificar o backup antes.

## Proximas etapas

1. Exportacao completa e preflight de integridade da base Access copiada:
   todos TIPO C/D, identificadores, fundos nulos/valores fora do dominio,
   comprovantes e respectivos tamanhos/hash, sem enviar dados reais ao GitHub.
2. Importacao reproduzivel e transacional, conciliacao de totais e contagens,
   preservacao de CODCONTA e sincronizacao final da sequencia sob exclusividade.
3. Prova de ODBC em frontend isolado, validacao de INSERT/UPDATE/concorrencia,
   consultas/relatorios, cadastros, aprovacoes, cancelamentos e quitacoes.
4. Adaptador Django, auditoria e permissoes coerentes, anexos por API privada,
   conciliacao de NF e adaptacao do Bridge/consolidacao. Uma fonte oficial
   financeira apos cutover; nenhuma dupla gravacao.
