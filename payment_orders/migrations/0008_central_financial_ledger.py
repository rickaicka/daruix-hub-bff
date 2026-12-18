"""Create the central PostgreSQL ledger; no import and no switch of data source.

The frozen column specification was checked against the Access schema export
(2026-12-15) and the DAO inventory (2026-12-17). Keep the old identifiers for
ODBC compatibility. The Access attachment field is intentionally normalized.
"""

from django.db import migrations


FORWARD_SQL = [
    'CREATE SCHEMA financeiro;',
    'REVOKE ALL ON SCHEMA financeiro FROM PUBLIC;',
    """
CREATE TABLE financeiro."T_LANÇAMENTOS" (
    "CODCONTA" integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    "centronome" varchar(50),
    "notaFiscalID" integer,
    "notaFiscalNúmero" varchar(255),
    "pc" varchar(50),
    "propostaID" integer,
    "fornec" varchar(255),
    "fornecedorID" integer,
    "favorecido" varchar(255),
    "favorecidoID" integer,
    "pagador" varchar(20) NOT NULL,
    "pagadorID" integer,
    "LANÇAMENTO" varchar(45),
    "dataDeEmissao" timestamp without time zone DEFAULT (CURRENT_TIMESTAMP AT TIME ZONE 'America/Sao_Paulo'),
    "TIPO" varchar(50),
    "VALORC" numeric(19,4) DEFAULT 0,
    "statusC" varchar(50) DEFAULT 'em aberto',
    "VALORD" numeric(19,4) DEFAULT 0,
    "statusD" varchar(50) DEFAULT 'Em Aberto',
    "VENCIMENTO" timestamp without time zone NOT NULL,
    "OBS" text,
    "PAGAMENTO" timestamp without time zone,
    "AUT" varchar(50) DEFAULT 'Não',
    "SOLICITANTE" varchar(50),
    "responsavel" varchar(50),
    "cheque" boolean,
    "cartaoDeCredito" boolean DEFAULT false,
    "duplicata" boolean,
    "deposito" boolean,
    "dinheiro" boolean,
    "debitoCC" boolean DEFAULT false,
    "dda" boolean DEFAULT false,
    "pix" boolean DEFAULT false,
    "ag" varchar(50) DEFAULT '-',
    "cc" varchar(50) DEFAULT '-',
    "bc" varchar(200) DEFAULT '-',
    "operacaoNumero" varchar(255),
    "ref" text,
    "c-c" boolean,
    "poup" boolean,
    "cf" varchar(50) DEFAULT 'Não',
    "nombanco" varchar(50) DEFAULT '-',
    "numbanco" varchar(50) DEFAULT '-',
    "DO" varchar(50),
    "ve" varchar(50),
    "baixadopor" varchar(255),
    "lancamentoTipo" varchar(255) DEFAULT 'comum',
    "permitirEdicao" integer DEFAULT 0,
    "vencimentoParaOProximoMes" boolean DEFAULT false,
    "ordemDeCompraNumero" varchar(255),
    "contatipo" varchar(255),
    "valorDaNotaFiscalAnterior" double precision,
    "valorDaNotafiscalAtual" double precision,
    "numeroNotaFiscalAnterior" varchar(255),
    "numeroNotaFiscalAtual" varchar(255),
    "notafiscalUsada" integer DEFAULT 0,
    "controleDeDuplicidade" varchar(255),
    "contaBancariaId" integer,
    "contarop" integer,
    "ocultarRegistro" integer DEFAULT 0,
    "salarioTotal" numeric(19,4),
    "adiantamento" numeric(19,4),
    "planoMedico" numeric(19,4),
    "valeAlimentacao" numeric(19,4),
    "horaExtra60Valor" numeric(19,4),
    "horaExtra100Valor" numeric(19,4),
    "horaExtra60Quantidade" integer,
    "horaExtra100Quantidade" integer,
    "valorTotalAReceber" numeric(19,4),
    "cancelada" boolean DEFAULT false,
    "motivoDoCancelamento" varchar(255),
    "VALOR QUITADO" numeric(19,4),
    "parcelaInicial" smallint DEFAULT 0,
    "quantidadeDeParcelas" smallint DEFAULT 0,
    "pixTipo" varchar(255),
    "pixChave" varchar(255),
    "autorizadoPor" varchar(255),
    "autorizadoEm" timestamp without time zone,
    "cnoID" integer,
    "opDescartada" boolean DEFAULT false
);
""",
    "CREATE INDEX \"lanctos_contabancariaid_idx\" ON financeiro.\"T_LANÇAMENTOS\" (\"contaBancariaId\");",
    "CREATE INDEX \"lanctos_favorecidoid_idx\" ON financeiro.\"T_LANÇAMENTOS\" (\"favorecidoID\");",
    "CREATE INDEX \"lanctos_fornecedorid_idx\" ON financeiro.\"T_LANÇAMENTOS\" (\"fornecedorID\");",
    "CREATE INDEX \"lanctos_notafiscalid_idx\" ON financeiro.\"T_LANÇAMENTOS\" (\"notaFiscalID\");",
    "CREATE INDEX \"lanctos_pagadorid_idx\" ON financeiro.\"T_LANÇAMENTOS\" (\"pagadorID\");",
    "CREATE INDEX \"lanctos_propostaid_idx\" ON financeiro.\"T_LANÇAMENTOS\" (\"propostaID\");",
    "CREATE INDEX \"lanctos_pixchave_idx\" ON financeiro.\"T_LANÇAMENTOS\" (\"pixChave\");",
    "CREATE INDEX \"lanctos_cnoid_idx\" ON financeiro.\"T_LANÇAMENTOS\" (\"cnoID\");",
    """
CREATE TABLE financeiro.payment_order_attachments (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    codconta integer NOT NULL REFERENCES financeiro."T_LANÇAMENTOS" ("CODCONTA") ON DELETE RESTRICT,
    filename varchar(255) NOT NULL CHECK (filename <> ''),
    storage_key text NOT NULL UNIQUE CHECK (storage_key <> ''),
    sha256 varchar(64) NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    size_bytes bigint NOT NULL CHECK (size_bytes > 0),
    created_at timestamp with time zone NOT NULL DEFAULT CURRENT_TIMESTAMP
);
""",
    'CREATE INDEX payment_order_attachments_codconta_idx ON financeiro.payment_order_attachments (codconta);',
    'REVOKE ALL ON ALL TABLES IN SCHEMA financeiro FROM PUBLIC;',
    'REVOKE ALL ON ALL SEQUENCES IN SCHEMA financeiro FROM PUBLIC;',
]


# Never silently destroy migrated finance data on rollback. PostgreSQL DDL
# runs within the Django migration transaction, including these locks.
REVERSE_SQL = [
    """
LOCK TABLE financeiro."T_LANÇAMENTOS", financeiro.payment_order_attachments
IN ACCESS EXCLUSIVE MODE;
""",
    """
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM financeiro."T_LANÇAMENTOS")
       OR EXISTS (SELECT 1 FROM financeiro.payment_order_attachments) THEN
        RAISE EXCEPTION 'Financeiro: rollback bloqueado; existem dados na estrutura centralizada.';
    END IF;
END;
$$;
""",
    'DROP TABLE financeiro.payment_order_attachments;',
    'DROP TABLE financeiro."T_LANÇAMENTOS";',
    'DROP SCHEMA financeiro;',
]


class Migration(migrations.Migration):
    atomic = True
    dependencies = [('payment_orders', '0007_payment_consolidation')]
    operations = [
        migrations.RunSQL(sql=FORWARD_SQL, reverse_sql=REVERSE_SQL),
    ]
