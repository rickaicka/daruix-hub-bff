# Etapa 3B.1 — Piloto de criação avulsa na fonte central

> Contrato inicial. A extensão em [Etapa 3B.2](financeiro-centralizado-etapa3b-formas.md)
> substitui os limites de modalidades e seleção de conta bancária.

O CODCONTA é atribuído pelo PostgreSQL ao executar INSERT na tabela
`financeiro."T_LANÇAMENTOS"`. Não há reserva, MAX()+1, envio de CSV,
escrita no Access, espelho de valores nem registro em PaymentOrder.
A mesma identidade servirá a outros escritores, inclusive ODBC, depois
do cutover. Lacunas de sequência depois de rollback são normais.

## Ativação

Por padrão, os dois flags estão desabilitados:

```dotenv
PAYMENT_ORDER_CENTRAL_READ_ENABLED=false
PAYMENT_ORDER_CENTRAL_WRITE_ENABLED=false
```

A migration 0010 cria somente metadados de idempotência e autoria:
`public.payment_orders_central_order_request`, que contém request_id, codconta,
actor_id, fingerprint e created_at. Duas FKs protegem o lançamento e
o autor. Não altera os 80 campos históricos nem a sequência. Rollback
da migration é recusado após a primeira solicitação registrada.
Os metadados ficam no schema do Hub, separados da tabela compartilhada.
O recorte anterior somente aceita a nova dependência enquanto estiver vazia.

Para desenvolvimento, executar os testes no banco descartável do Django.
Não habilitar os flags em produção, homologação compartilhada, ou no banco
local com dados reais até validar o contrato com o desenvolvedor do Access.
Para a mudança operacional, desligar os escritores antigos *em todas as
instâncias* e revisar a integração ODBC, os relatórios, as permissões do
banco e as tabelas auxiliares. Os flags são controle da aplicação,
não um bloqueio global de escritores antigos ou de acesso direto ao banco.

## POST /api/payment-orders/central/create/

O endpoint exige ambos os flags e usuário autenticado em DIRETORIA,
CONTROLADORIA ou RH. RH cria RH e só usa PCs operacionais autorizados.
Os outros perfis criam comum. ADMINISTRADOR não cria OP. O PC passa pela
política existente, e o pagador e favorecido devem estar ativos, com IDs
legados válidos. O UUID deve ser gerado uma vez pelo cliente por solicitação
e reutilizado em todos os reenvios.

Campo | Contrato
--- | ---
request_id | UUID obrigatório e imutável
pc | código de PC cadastrado ou administrativo configurado
payer, beneficiary | IDs Django dos cadastros ativos e obrigatórios
supplier, cost_center | IDs Django opcionais, com origem legada confirmada
amount | decimal positivo, até 16 dígitos e 2 casas
due_date | dia útil confirmado pelo calendário local existente, não anterior à emissão
description | texto obrigatório, até 45 caracteres (LANÇAMENTO)
reference, notes | textos opcionais, até 5000 caracteres
payment_method | DINHEIRO ou DUPLICATA, exatamente os flags verificados

O cliente **não** envia CODCONTA, AUT, TIPO, situação, tipo da OP, autor,
data de emissão, quitação, NF, OC, conta bancária, comprovante ou item
de centro de custo. Campos extras são recusados. O endpoint usa uma
transação única: trava a solicitação por UUID, valida referências,
insere lançamento pendente e metadado, e retorna CODCONTA oficial.
201 para criação, 200 para repetição idêntica; 409 se o UUID já pertence
a outro autor ou payload, ou se a OP original deixou de estar visível.
Falha de banco retorna 503 e desfaz os registros; não tenta outra fonte.

Mapeamento inicial:
- TIPO D, AUT Não, statusD Em Aberto, VALOR QUITADO 0, VALORC 0;
  PAGAMENTO, autorizadoPor e autorizadoEm ausentes.
- PC e propostaID obtidos do cadastro existente; PC administrativo
  explicitamente configurado pode não ter propostaID. Uma proposta
  cadastrada sem legacy_id é recusada neste piloto.
- Payer, Beneficiary, Supplier gravam os respectivos IDs de origem
  e nomes. O fornecedor opcional exige vínculo confirmado do favorecido.
- centronome recebe nome do centro; SOLICITANTE recebe o nome do usuário
  autenticado (hipótese de exibição a confirmar nos relatórios). O autor
  inequívoco fica em actor_id. Não há truncamento de nomes.
- Dinheiro ou duplicata selecionam somente o flag correspondente.
  Duplicata é o nome literal do campo legado, não uma equiparação
  automática a qualquer boleto. Não preenche regras de conta/banco.
- dataDeEmissao é o default do banco (horário civil São Paulo).

A listagem e detalhe da etapa 3A permanecem leitura/projeção.
A resposta usa a projeção protegida, sem ref, OBS ou dados bancários;
read_only=true significa que não oferecemos edição nesse contrato.
O endpoint antigo de criação, criação por NF, alteração, exclusão e
decisão do Hub é bloqueado enquanto o flag de escrita central está ativo.
Se existir qualquer OP antiga em PaymentOrder, a criação central é
recusada até conciliação. As consultas anteriores não são redirecionadas.

## Limites deliberados

Esta é a primeira etapa de escrita, **não liberação operacional**:
- Sem edição, aprovação, reprovação, baixa ou cancelamento.
- Sem contas bancárias, PIX, DDA, cheque, depósito, cartão ou débito CC:
  precisam do mapeamento dos campos/copias utilizados pelos relatórios.
- Sem vínculos a OCs/NFs, parcelamento, comprovantes ou item de centro
  de custo (mapeamento futuro). Nenhuma reserva/baixa fiscal foi efetuada.
- Cadastros novos do Hub sem ID Access não são liberados ainda.
- A proteção do metadado impede excluir fisicamente a OP criada nesta
  etapa; futuro fluxo de exclusão/cancelamento deve preservar a auditoria.

Os testes usam apenas valores fictícios em banco criado pelo Django:
numeração iniciando após um CODCONTA legado, segundo escritor SQL,
idempotência sequencial e concorrente, permissões, mapeamentos, rollback,
flags e rejeição de dados inválidos. ODBC real não foi testado aqui.
