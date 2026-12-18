# Financeiro centralizado — etapa 3B.5: comprovantes

Pré-requisitos: etapas anteriores, migrations até 0012. A 0013 cria apenas
`public.payment_orders_central_proof` e uma FK RESTRICT para a tabela de
anexos existente. Não recria/importa/remove os 9648 anexos históricos, não
modifica T_LANÇAMENTOS, não consome CODCONTA e não cria outra OP ou baixa.

A etapa 3B.5a adiciona a migration 0014: comprovantes ficam vinculados à
solicitação, inicialmente sem baixa, com valor monetário declarado (duas casas
decimais), revisão da OP, autor e data. A migration exige que as tabelas de
baixas e vínculos Hub estejam vazias; recusa avançar ou voltar caso existam
registros a conciliar. Não toca nos anexos históricos, lançamentos ou sequência.

Uma OP aprovada permite um ou mais PDFs antes da baixa. O valor individual
é informado/conferido pelo responsável autorizado; não é extraído pelo OCR.
A soma de comprovantes ativos não pode exceder VALORD. Enquanto menor,
a OP permanece Em Aberto com VALOR QUITADO=0. Quando igual, a confirmação
explícita da baixa verifica os arquivos e, na mesma transação PostgreSQL,
registra a única baixa integral, vincula os PDFs ativos e muda statusD para
Quitado. Não existe baixa parcial. Não há quitação automática por upload.
Um comprovante incorreto pode ser invalidado, com motivo e responsável,
antes da baixa; seu histórico e arquivo permanecem, mas sem efeito na soma.
Enquanto houver comprovantes ativos, edição/reaprovação fica bloqueada.
Se todos forem invalidados, as permissões existentes de edição voltam a valer;
a auditoria dos comprovantes invalidados permanece disponível.

## Flags e armazenamento

- PAYMENT_ORDER_CENTRAL_READ_ENABLED: flag existente para consulta de OP.
- PAYMENT_ORDER_CENTRAL_WRITE_ENABLED: flag existente para gravações.
- PAYMENT_ORDER_CENTRAL_PROOF_READ_ENABLED: default False.
- PAYMENT_ORDER_CENTRAL_PROOF_UPLOAD_ENABLED: default False.
- PAYMENT_ORDER_PRIVATE_ATTACHMENTS_ROOT: default vazio; caminho absoluto
  **dentro do container Linux**, montado em volume persistente privado.
  Deve ser o mesmo diretório passado a --storage-dir na carga anterior,
  contendo `legacy-access/`. Não criar outro histórico nem copiar arquivos
  por download da API. Não expor via Nginx, /media, static ou Git.
- A mesma lista PAYMENT_ORDER_CENTRAL_SETTLEMENT_ROLES controla upload,
  com as mesmas restrições de PC e tipo da baixa (RH só suas próprias
  OPs RH, se RH for explicitamente autorizado).
- Somente leitura: é possível habilitar consulta dos comprovantes antigos
  mantendo todas as flags de escrita/upload desligadas. OPs do Access
  continuam somente leitura; não inferir a baixa de um anexo antigo.

Verificar primeiro os mounts e permissões do usuário Django. O diretório
deve ficar fora de BASE_DIR e MEDIA_ROOT e não ser publicado pelo servidor.
Não montar no container uma pasta de produção para testar escrita.
A publicação de arquivo é POSIX (Linux), com hardlink atômico no mesmo
diretório; validar o comportamento no volume Docker escolhido.
Não ativar as novas flags até definir as regras operacionais e validar
o volume real. Os testes usam PDFs sintéticos e diretório temporário.

## API

Base `/api/payment-orders/central/<codconta>/attachments/`.

- GET: lista paginada after_id/limit (máximo 200); ID, nome, tamanho,
  origem LEGACY/HUB, baixa e autor/data quando se tratar de upload Hub.
  A filtragem da OP (PC, tipo, perfil, recorte temporal) ocorre no servidor.
  Nunca devolver storage_key, caminho absoluto, URL pública ou credenciais.
- GET <attachment_id>/: valida vínculo/escopo e confere SHA-256 e tamanho
  do arquivo antes de servir download autenticado. Content-Disposition
  attachment, application/octet-stream, no-store e nosniff.
  Histórico não PDF também pode ser baixado como binário, sem conversão.
- POST multipart/form-data: upload_id UUID, expected_revision da OP aprovada, amount (valor
  conferido do PDF), file (um PDF). Para vários documentos, fazer um POST por
  arquivo com UUID distinto. 201 upload novo; 200 replay exato; 409
  divergência, UUID em outro contexto ou arquivo ativo duplicado na mesma OP;
  400 tipo/nome/tamanho/valor inválido ou soma superior ao total, 403 perfil, 404 OP/anexo inacessível,
  503 flags, armazenamento ou banco indisponível.
- POST <attachment_id>/void/: JSON {"reason": "motivo"}; invalida um
  comprovante pendente (mesmas permissões de upload). Não apaga arquivo.
- GET workflow/: proofs.declared_total, remaining, pending_count, linked_count,
  voided_count; actions.attach_proof, void_proof e settle. Listagem retorna
  amount e status LEGACY, PENDING, LINKED ou VOIDED; históricos não têm valor
  declarado. Após quitação, não aceitar novos comprovantes nem invalidação.
- POST settle/: exige soma exata, pelo menos um comprovante ativo e bytes
  íntegros de todos os PDFs vinculados. Replay idempotente da mesma baixa.

Limites provisórios: 20 MiB por PDF, 50 por OP inclusive invalidados.
Configurar limite de corpo HTTP no proxy/API antes da produção. Somente
PDF; a conferência do arquivo valida formato e integridade, não realiza
OCR, antivírus, confirmação bancária ou garantia de autenticidade. O valor
declarado deve ser conscientemente conferido pelo usuário.

## Segurança e atomicidade

Acesso ao disco via diretórios/descritores sem seguir symlinks. Nomes
armazenados são gerados pelo servidor; não confiar no nome informado como
caminho. Diretório e arquivos privados, publicação imutável sem sobrescrever;
hash preservado nos metadados. Bloqueio de UUID e da OP evita reenvios
duplicados e concorrência com baixas. A FK protege o metadado do anexo
contra exclusão. Upload duplicado de conteúdo ativo na mesma OP é recusado.
A integridade física é verificada na baixa e no download.

Banco e filesystem não compartilham transação. Em caso de falha depois da
publicação privada pode sobrar arquivo não referenciado; não apagar
automaticamente após erro ambíguo de commit. Retry exato com o mesmo UUID
reutiliza/verifica o arquivo. Um arquivo divergente não é substituído.
A limpeza de órfãos deverá ser feita por ferramenta privada de auditoria,
após confirmar referências. Arquivos publicados devem permanecer imutáveis
e com backup. Não expor volumes privados a usuários/serviços não confiáveis.

Rollback 0013 e 0014 bloqueado quando existirem vínculos de comprovantes de baixa.
O recorte pós-importação continua proibido quando existirem solicitações
Hub e reconhece a nova FK somente para sua validação em ambiente vazio.

## Verificação local

Executar check de migrations e suite payment_orders + fiscal_invoices.
Após validação, aplicar migrations 0013 e 0014 mantendo flags de
escrita/upload desligadas. Esperado: 14885 lançamentos; máximo 33177,
próximo 33178; 9648 comprovantes históricos; 0 solicitações/eventos/baixas/
comprovantes de baixas Hub, se nenhum dado novo tiver sido criado.
