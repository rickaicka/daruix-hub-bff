# Financeiro centralizado — etapa 2: primeira carga (local)

A migration 0008/0009 ja deve estar aplicada. Este comando nao muda as rotas
e modelos de OP/NF, o Bridge, a consolidacao nem o frontend Access. Nao usa
Access/ODBC e nao concede acesso. Nao usar em producao, homologacao compartilhada
ou banco com clientes operacionais. Use uma copia exportada completa e
o backup do banco local verificado anteriormente.

## Contrato da carga

* `export-manifest.json`, `lancamentos.ndjson`, `comprovantes.ndjson` e
  `attachments/`, exatamente como produzidos pelo exportador DAO v1.
* Valida contrato congelado de 80 campos, hashes dos NDJSON, tipos, nulidade,
  datas civis, moedas Decimal (4 casas), chaves crescentes unicas, totais
  por TIPO e metadados/bytes/hash de cada anexo. Nao infere valores de campos
  nulos e nao filtra lancamentos TIPO diferente de D/C.
* Simulacao padrao: somente leituras dos arquivos e do banco, sem criar
  diretorios, copiar arquivos, inserir dados ou consumir a sequencia. O
  destino vazio e a estrutura obrigatoria sao verificados.
* Aplicacao: transacao unica, lock exclusivo NOWAIT nas duas tabelas, nova
  verificacao de destino vazio, publicacao dos arquivos privados, INSERT
  explicito com OVERRIDING SYSTEM VALUE, releitura integral de todas as
  colunas e vinculos, ALTER COLUMN RESTART WITH max(CODCONTA)+1. Nao usar
  setval/nextval fora da transacao. Nao faz UPSERT e recusa qualquer carga
  inicial sobre um destino que ja contenha dados.
* O numero seguinte e apenas o da copia local; verificar a autonumeracao
  original e refazer o inventario/carga final durante o cutover real, quando
  nao houver mais escritores no Access legado.
* Nao se infere data historica do comprovante: created_at corresponde ao
  registro do metadado no PostgreSQL.

## Armazenamento privado

Monte a exportacao como somente leitura, e um diretorio persistente separado
como escrita. Nunca use MEDIA_ROOT, um diretorio servido pelo nginx, o Git
ou o filesystem efemero de um container descartavel. As chaves ficam sob
`legacy-access/<sha-da-origem>-<sha-dos-metadados>/attachments/`. O nome
original permanece apenas como metadado; nunca e usado como caminho.

O diretorio de destino deve estar sob controle exclusivo local (nao conceder
acesso a outros usuarios, nem servir via HTTP). A rotina verifica os hashes
na origem, copia os arquivos para um staging no mesmo filesystem, verifica-os
durante a copia, sincroniza e renomeia o diretorio completo antes de inserir
metadados no banco. O namespace e imutavel. Nao sobrescreve arquivos existentes.
Se a transacao falhar, a copia privada completa podera permanecer, sem vinculos
no banco; uma nova tentativa com o destino ainda vazio valida e reutiliza essa
copia. Nao apagar a copia publicada automaticamente, pois em falhas de conexao
o resultado do COMMIT pode precisar de verificacao. Em caso de queda durante
staging, pode restar uma pasta .import-* sem uso; revisar manualmente.
O SQL e atomico, mas filesystem e PostgreSQL nao constituem uma unica
transacao distribuida. Backup e restauracao futuros devem incluir o diretorio
privado junto do PostgreSQL. Em Windows, configurar ACLs do diretorio no host;
chmod dentro do Docker nao substitui a protecao do Windows.

## Execucao local (PowerShell)

Na raiz do BFF, apos os testes:

    $exportDir = "D:\Backups\Daruix\financeiro-export-20261218-103823-1d96b3ea"
    $storageDir = "D:\Backups\Daruix\financeiro-central-storage"
    New-Item -ItemType Directory -Force -Path $storageDir | Out-Null

    docker compose -f docker-compose.local.yml run --rm --no-deps -T --entrypoint python `
      -v "${exportDir}:/financeiro-export:ro" `
      -v "${storageDir}:/financeiro-storage" `
      bff manage.py import_central_financial_ledger `
      --export-dir /financeiro-export --storage-dir /financeiro-storage `
      --expected-database sgo-daruix-web

Somente apos conferir a simulacao, confirmar novamente que o banco e local,
que nao existem outros escritores e que o armazenamento e privado. Repetir
o comando com `--confirm-isolated-local --apply`. Conferir a saida final
e manter a exportacao original e o backup. O comando nao ativa a API, ODBC
nem a leitura da tabela central pelo Hub.


## Recorte opcional por data de emissao

Acrescente `--from-year 2020` somente depois de confirmar que esse e o
criterio escolhido. O corte e inclusivo em 01/01/2020 00:00:00 e usa o
campo `dataDeEmissao` (sem conversao de fuso ou substituicao por vencimento).
Todos os lancamentos e anexos da exportacao original sao validados antes
da selecao. A exportacao nao e editada nem apagada.

Por padrao, o modo de recorte exclui as emissoes anteriores ao ano e
as datas de emissao nulas. A simulacao discrimina esses casos, eventuais
debitos ativos em aberto excluidos, anexos e totais. Sem `--from-year`,
a carga integral continua inalterada.

* `--keep-older-open`: retencao opcional de lancamentos TIPO D,
  statusD "Em Aberto", nao cancelados e nao descartados (mesmo sem emissao).
  Nao infere saldo nem altera valores; e uma excecao explicita ao corte.
* `--keep-undated`: retencao opcional de todos os lancamentos sem emissao.

Apenas anexos das OPs selecionadas sao copiados. O namespace privado do recorte
inclui o ano e as excecoes, evitando confusao com uma carga integral.
A sequencia continua baseada no maior CODCONTA da exportacao integral
validada, inclusive se o maior identificador for excluido pelo recorte.
Compare as contagens na simulacao e use as mesmas opcoes na aplicacao.
O importador continua recusando qualquer destino ja populado: nao executa
DELETE, UPDATE ou truncamento nem altera uma carga anterior.
