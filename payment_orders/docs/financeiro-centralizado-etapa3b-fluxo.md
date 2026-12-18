# Financeiro centralizado — etapa 3B.3: edição e decisões

Pré-requisito: etapas 1, 2, 3A, 3B.1 e 3B.2. A migração 0011 adiciona somente
metadados de fluxo e eventos do Hub. Não modifica as linhas, PKs, anexos
ou sequência de `financeiro."T_LANÇAMENTOS"`. Sem conexão de escrita com
Access/Bridge e sem cópia de OP em PaymentOrder.

## Piloto, permissões e segurança

As duas flags existentes (PAYMENT_ORDER_CENTRAL_READ_ENABLED e
PAYMENT_ORDER_CENTRAL_WRITE_ENABLED) habilitam o fluxo de escrita; manter
a escrita desligada fora do banco de testes. Não substituir a tabela do Access
por vínculo ODBC neste passo. As consultas centrais continuam GET-only.

- Somente OPs manuais criadas pelo Hub após a 0011 recebem fluxo editável.
  OPs importadas/do Access ficam em consulta. Solicitações Hub pré-0011
  ficam bloqueadas para revisão, sem inferir aprovação ou autor.
- ADMINISTRADOR e DIRETORIA aprovam/reprovam. DIRETORIA pode editar mesmo
  após primeira aprovação. Criador (DIRETORIA, CONTROLADORIA ou RH) pode
  editar antes da primeira aprovação. Escopo PC e tipo preservados.
- Toda edição efetiva exige motivo e reabre a análise após decisão,
  retirando autorização anterior. A primeira aprovação permanece registrada:
  depois dela, só DIRETORIA edita.
- Aprovação grava AUT=Sim, autorizadoPor e autorizadoEm (horário civil de SP).
  Reprovação exige motivo, grava AUT=Não e limpa os campos de autorização.
  A distinção entre PENDING e REJECTED é metadado do Hub: não se presume
  que um campo de cancelamento ou pagamento do Access represente reprovação.
  Validar esse significado com o desenvolvedor do legado antes do uso ODBC.
- Nenhuma ação quita, cancela, exclui ou paga OP, move arquivos, vincula OC/NF
  ou importa histórico. OP com comprovante ou divergência fica bloqueada.
- Lock transacional sobre metadados e lançamento e expected_revision evitam
  sobrescrever alterações concorrentes e o digest de valores escalares detecta
  divergência externa. Isso não impede alterações feitas diretamente no banco
  após o commit, nem detecta alteração externa que retorne ao estado anterior.
  Em divergência, não atualizar o hash nem liberar automaticamente: requer
  processo separado de conciliação antes do corte.
- Eventos gravados na mesma transação: autor, data, revisão, ação, motivo,
  estado anterior/atual e campos alterados. Valores anteriores/novos somente
  de VALORD, VENCIMENTO e PC; outros campos têm marcador de alteração,
  sem dados bancários. Não inserir dados sigilosos no motivo. Histórico
  limitado aos últimos 100 eventos e filtrado por visibilidade de PC.
  Auditoria de serviço, não um log inviolável de alterações ODBC.
- Mudar destino exige reenviar o conjunto completo; campos bancários antigos
  são limpos. Alterar outro campo preserva o snapshot original.
- Rollback da migração 0011 é bloqueado enquanto existir histórico de fluxo.

## Contratos HTTP

Autenticação/escopos iguais aos demais endpoints OP. Base:
`/api/payment-orders/central/<codconta>/`.

- GET workflow/: status do fluxo Hub, revision, first_approved_at, created_by_id,
  reconciliation_required, actions (edit, approve, reject), events.
  Se reconciliation_required, o status é somente o último estado registrado
  pelo Hub, não uma garantia da autorização atual.
- PATCH workflow/: campos opcionais pc, payer, cost_center, amount, due_date,
  description, reference, notes, destination (objeto completo contendo
  beneficiary, supplier opcional, payment_method, bank_account e pix_mode
  conforme etapa 3B.2). Sempre enviar expected_revision e reason.
- POST approve/: expected_revision, reason opcional.
- POST reject/: expected_revision, reason obrigatório.
- 409: revisão stale, divergência, duplicação de decisão ou estado inseguro.
  Reconsultar sem reenviar automaticamente. 404: não localizado/sem fluxo ou
  fora do escopo. 403: ação não permitida. 503: flag desligada ou falha de DB.
- GET central/<codconta>/ mantém projeção anterior de consulta; não expõe
  dados bancários, referência, OBS, nem atribui permissões de escrita.

Exemplo PATCH (dados sintéticos; não enviar a banco real):
```json
{"expected_revision":1,"reason":"Correção do valor","amount":"150.00"}
```

## Validação

Executar `manage.py makemigrations payment_orders --check --dry-run` e
`manage.py test payment_orders fiscal_invoices --noinput` no ambiente local,
com banco de testes independente. Esperados 217 testes.

Após aprovação, aplicar a migração 0011 no banco local, mantendo escrita
desabilitada; consultar contagem/máximo CODCONTA, sequência, contagem de
solicitações e eventos. Devem continuar 14885, 33177, próximo 33178,
0 solicitações e 0 eventos (caso não tenham sido criadas OPs desde a etapa
anterior). Não testar POST/PATCH com o banco carregado.
