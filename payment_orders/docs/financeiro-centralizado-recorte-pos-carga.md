# Recorte apos a carga integral local

Caso a carga integral ja tenha sido aplicada, o importador inicial continua
recusando um destino populado. Use a rotina exclusiva de recorte somente no
banco de desenvolvimento isolado, sem clientes Access/Hub gravando nele.
Nao usar em producao ou homologacao compartilhada.

O comando prune_central_financial_ledger valida a exportacao integral, os
arquivos privados existentes, cada valor escalar e cada vinculo de anexo
atual do PostgreSQL. Se houver qualquer dado novo, alterado ou ausente,
relacionamento adicional, trigger ou regra customizada, a rotina recusa
o recorte. Nao usa TRUNCATE nem altera a numeracao. Mantem os storage_keys
originais dos comprovantes retidos. Os arquivos privados fisicos (inclusive
dos lancamentos excluidos) e a exportacao integral permanecem intactos.

O recorte utiliza as mesmas opcoes e criterio de emissao do importador
inicial. A simulacao usa SHARE NOWAIT para impedir concorrencia com
escritores durante a conferência; a aplicacao usa ACCESS EXCLUSIVE NOWAIT,
nova conferencia integral, DELETE dos metadados dos anexos excluidos antes
dos respectivos lancamentos, e releitura de todos os dados selecionados.
Qualquer divergencia aborta a transacao. A sequencia atual nao e reiniciada
nem consumida pelo comando.

Simule primeiro com:

    docker compose -f docker-compose.local.yml run --rm --no-deps -T --entrypoint python `
      -v "${exportDir}:/financeiro-export:ro" `
      -v "${storageDir}:/financeiro-storage:ro" `
      bff manage.py prune_central_financial_ledger `
      --export-dir /financeiro-export --storage-dir /financeiro-storage `
      --expected-database sgo-daruix-web --from-year 2020

Apos revisar a simulacao e confirmar as excecoes desejadas
(--keep-older-open, --keep-undated), mantenha a exportacao integral e os
arquivos privados, confirme isolamento local e repita com as mesmas opcoes,
--apply --confirm-isolated-local --expected-removed N, e escolha uma das
confirmacoes (N corresponde a quantidade de lancamentos a remover da
simulacao aprovada):

* --confirm-backup: backup atualizado do PostgreSQL.
* --confirm-legacy-history: preservacao da base Access integral e da
  exportacao validada, sem exigir novo backup do PostgreSQL. O Hub e o
  PostgreSQL nao armazenam uma segunda tabela historica dos excluidos;
  nao se cria nenhuma rota para consulta ao historico Access.

As flags nao criam backups. A segunda opcao aceita explicitamente que
uma carga historica futura dependeria do Access/exportacao, sem recuperar
necessariamente os metadados internos da carga PostgreSQL eliminada.
O comando usa somente os arquivos exportados e o banco local, nao
estabelece conexao com o Access ou Bridge.

Nao reutilizar apos alteracao do livro central; a rotina exige a carga
integral exatamente igual a exportacao. Nao apagar arquivos fisicos
automaticamente. Se necessario reduzir espaco em disco, tratar arquivo
historico e retencao em uma etapa separada.
