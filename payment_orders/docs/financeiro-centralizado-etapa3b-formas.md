# Etapa 3B.2 — Formas de pagamento e snapshot bancário

Extensão do piloto de criação avulsa da etapa 3B.1. Não há migration,
alteração do legado histórico nem habilitação automática dos flags.

## Evidência da base local

14.692 débitos: 711 sem forma selecionada e 16 com duas formas. Somente
uma OP tinha contaBancariaId preenchido e correspondente ao catálogo.
A comparação indireta por favorecido/agência/conta encontrou poucas
correspondências. Isso não prova que os dados históricos eram inválidos
nem autoriza associar contas por similaridade. O histórico permanece intacto.

## Contrato de criação

Mesmo endpoint POST /api/payment-orders/central/create/, mesmas políticas
de acesso, calendário, tabela oficial, CODCONTA gerado pelo banco e UUID
idempotente. payment_method aceita oito valores:

| Valor API | Flag T_LANÇAMENTOS |
|---|---|
| CHEQUE | cheque |
| CARTAO_DE_CREDITO | cartaoDeCredito |
| DUPLICATA | duplicata |
| DEPOSITO | deposito |
| DINHEIRO | dinheiro |
| DEBITO_CC | debitoCC |
| DDA | dda |
| PIX | pix |

Uma única escolha é obrigatória em novas OPs. A API não aceita flags
brutos. O campo opcional bank_account recebe o ID Django do cadastro
BankAccount (não o ID Access). Para DEPOSITO e PIX, esse campo é obrigatório.
Para PIX, pix_mode deve ser KEY (chave) ou ACCOUNT (dados da conta).
O modo é inválido nos demais métodos. Os seis outros métodos não exigem
conta, mas uma seleção explícita também salva o snapshot de coordenadas.

A conta deve estar ativa, possuir legacy_id válido e pertencer ao
favorecido. Para coordenadas bancárias, exige-se banco vinculado ativo,
nome e código do banco, agência, número da conta e tipo de conta.
Dígito e operação são opcionais; preserva-se zero e zeros à esquerda.
O número e dígito são unidos com hífen se o dígito existe. Valores longos
ou incompletos são recusados; não truncados. Preenchimento por cadastro:
contaBancariaId, ag, cc, nombanco, numbanco, contatipo, operacaoNumero
(quando disponível).

No PIX por chave, gravam-se contaBancariaId, pixTipo e pixChave do
cadastro. Exige-se a chave e seu tipo. Coordenadas bancárias não utilizadas
não são copiadas, e não é necessário ter um banco vinculado nesse modo.
PIX por conta exige coordenadas completas e não grava uma chave não usada.

Campos brutos de banco e PIX não são aceitos na requisição. O serviço não
valida a titularidade junto ao banco, não consulta sistemas externos e
não executa pagamento. O cadastro deve estar previamente conferido.

## Compatibilidade

O catálogo é lido dentro da transação de criação. A OP guarda o snapshot
de destino que não muda quando o cadastro é atualizado. Repetir um UUID
com os mesmos dados não regrava o destino, mesmo depois de alterar a conta.
Omitir os novos campos ou informá-los como null preserva o fingerprint
das solicitações 3B.1. Não foi introduzida outra fonte financeira.

As consultas centrais incluem payment_methods, lista com zero, uma ou
múltiplas modalidades observadas no lançamento. Não se deduz forma a
partir dos dados bancários, não se corrige o legado e não se expõem
dados bancários, chaves PIX ou o identificador de conta nessa projeção.

## Limites

Os campos bc, c-c e poup permanecem nos defaults legados; o diagnóstico
não verificou a semântica adotada pelos relatórios/VBA. O nome literal
de contatipo e os campos bancários são preservados, sem inferir outros
flags. A equivalência destes campos e o preenchimento de SOLICITANTE
ainda precisam ser conferidos em um teste ODBC/relatório isolado.

A política de preenchimento obrigatório para novos depósitos/PIX é
deliberadamente mais estrita que a encontrada no histórico. Ainda não
estão habilitadas edição, decisão, baixa, cancelamento, anexos ou
integração fiscal. Nenhuma operação em produção está liberada.
