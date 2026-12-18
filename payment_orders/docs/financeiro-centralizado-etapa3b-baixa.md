# Financeiro centralizado — etapa 3B.4: baixa e quitação

Pré-requisito: migrations 0008 a 0011 e etapas 3A/3B.1/3B.2/3B.3.
A migration 0012 cria apenas o histórico individual de baixas, vinculado a
eventos de auditoria do Hub. Não altera lançamentos, comprovantes, PKs ou
sequência de `financeiro."T_LANÇAMENTOS"`. Nenhuma escrita em Access/Bridge,
nenhuma transferência bancária e nenhuma segunda OP.

## Flags do piloto — manter desligadas no banco carregado

- PAYMENT_ORDER_CENTRAL_READ_ENABLED e PAYMENT_ORDER_CENTRAL_WRITE_ENABLED:
  flags existentes, ambas necessárias para qualquer mutação.
- PAYMENT_ORDER_CENTRAL_SETTLEMENT_ENABLED: default False.
- PAYMENT_ORDER_CENTRAL_SETTLEMENT_ROLES: lista CSV, default vazia
  (nenhum perfil pode baixar). Definir somente após aprovação da regra
  de negócio. Os testes usam DIRETORIA,CONTROLADORIA como cenário sintético.
  Perfis possíveis: ADMINISTRADOR, DIRETORIA, CONTROLADORIA, RH; se RH
  explicitamente habilitado, só pode baixar suas próprias OPs RH e PCs
  permitidos pela política existente.
- **Regra de negócio confirmada: somente baixa integral.** A antiga flag
  PAYMENT_ORDER_CENTRAL_PARTIAL_SETTLEMENT_ENABLED foi removida. Uma variável
  antiga com esse nome não habilita baixa parcial.

## Regras

- Somente OP manual criada pelo Hub após 0011, aprovada, íntegra e com saldo;
  proibida a adoção de OPs do Access/importadas. Não se concilia automaticamente
  a tabela central caso haja edição externa, comprovante separado não
  conciliado, OC ou NF vinculada, cancelamento ou histórico divergente.
- Baixa registra um pagamento integral já realizado. Valor em reais, positivo,
  com no máximo duas casas decimais, exatamente igual ao valor total aprovado.
  Uma única baixa para cada OP, com rejeição de valor menor, maior ou nova
  baixa após quitação. O status de aprovação permanece APPROVED após a baixa.
- Data efetiva obrigatória, entre a data da autorização atual (última
  aprovação) e hoje, no horário civil de São Paulo.
  Não exigir dia útil para registrar pagamentos reais já executados.
- Motivo obrigatório. Cada baixa possui UUID fornecido pelo cliente,
  valor, data, vínculo único ao evento (responsável, motivo, data de
  registro, revisão, OP). Enviar o mesmo UUID e mesmo payload em retries.
  Outra OP, autor ou dados usando o UUID geram conflito. Bloqueios de linha,
  revisão esperada e advisory lock garantem atomicidade e idempotência
  de reenvios, mas não identificam uma mesma transferência reentrada
  manualmente com outro UUID e revisão atual. Identificador de transação
  bancária continua pendente; a conferência do valor individual do PDF
  é manual, segundo a etapa 3B.5a.
- VALOR QUITADO recebe exatamente VALORD, statusD=Quitado, PAGAMENTO=data
  do pagamento e baixadopor=responsável. Uma única baixa por OP. Qualquer
  registro parcial/múltiplo anterior do piloto exige conciliação; não adotar
  nem completar automaticamente. Lançamentos históricos importados permanecem
  intactos e não entram no fluxo de baixa Hub.
  Validar o mapeamento com o desenvolvedor do Access antes do corte ODBC.
- Sem edição, nova aprovação/reprovação, exclusão, estorno ou alterações de
  destino após a primeira baixa; correção exige fluxo próprio. Nenhuma
  regra de rastreamento NF, descontos, multas, juros ou retenções é alterada.
- A etapa 3B.5a exige comprovantes ativos, íntegros e com soma exata do
  total aprovado antes da baixa. Enquanto incompleta a soma, nenhum valor
  quitado é lançado. Conferência explícita para registrar a baixa, não
  quitação automática. A conciliação com ODBC permanece etapa separada.
- Rollback da migration 0012 bloqueado se existir histórico de baixas.

## Contrato REST

POST `/api/payment-orders/central/<codconta>/settle/`, payload sintético:
```json
{
  "settlement_id": "d0f9416d-4d0c-4942-aba6-b2eb025c7a42",
  "expected_revision": 2,
  "amount": "123.45",
  "paid_on": "2026-12-18",
  "reason": "Registro de pagamento realizado"
}
```

201 baixa nova; 200 replay exato (retorna a baixa original e o fluxo atual);
409 divergência/revisão stale/OP não aprovada/sem saldo/UUID conflitante;
400 dados inválidos; 403 perfil não autorizado; 404 OP não localizada ou sem
fluxo no Hub; 503 escrita ou baixa desabilitada/falha de banco.

GET workflow/ inclui `financial` (status OPEN, PAID, valor, quitado,
saldo, data da última baixa) e `actions.settle`, adicionados ao contrato
existente. Em divergência financial=null e reconciliation_required=true.
O histórico inclui os dados individuais de cada baixa, limitado ao mesmo
recorte de auditoria de 100 eventos; histórico completo paginado futuro.
A listagem central anterior permanece somente leitura e não presume status
financeiro de lançamentos importados.

## Validação

Executar `manage.py makemigrations payment_orders --check --dry-run` e
`manage.py test payment_orders fiscal_invoices --noinput` com banco de testes
independente. Não enviar POST/PATCH no banco carregado.

Depois de validação local, aplicar 0012 com flags de escrita/baixa desligadas
e confirmar 14885 lançamentos, máximo 33177, próximo 33178, 0 solicitações,
0 eventos e 0 baixas, caso não tenham sido criadas OPs depois da etapa anterior.
