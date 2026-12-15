"""Export verified SGO auxiliary tables from a LOCAL COPY, using read-only ODBC.
Run with Windows Python matching the installed Access ODBC driver bitness.
No SQL writes; no payment records or attachments exported.
"""
import argparse
import json
from pathlib import Path
import os


def text(value):
    return '' if value is None else str(value).strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', required=True, type=Path, help='Cópia local de SGO_be.accdb')
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    if not args.db.is_file() or args.db.suffix.lower() not in ('.accdb', '.mdb'):
        parser.error('Informe uma cópia local válida do Access.')
    if args.output.exists():
        parser.error('O arquivo de saída já existe.')
    import pyodbc
    db = str(args.db.resolve())
    if ';' in db:
        parser.error('O caminho do Access nao pode conter ponto e virgula.')
    conn = pyodbc.connect(
        'DRIVER={Microsoft Access Driver (*.mdb, *.accdb)};DBQ=' + db + ';READONLY=TRUE;',
        readonly=True, autocommit=True,
    )
    def rows(table, columns):
        query = 'SELECT ' + ', '.join('[' + c + ']' for c in columns) + ' FROM [' + table + ']'
        return list(conn.cursor().execute(query))
    try:
        result = {}
        beneficiaries = rows('Favorecido', ['favorecidoID', 'fav', 'DOC1', 'DOC2', 'lblDoc1', 'lblDoc2', 'fornecedorID'])
        result['beneficiaries'] = []
        links = set()
        for key, name, doc1, doc2, label1, label2, supplier in beneficiaries:
            # Do not confuse RG or another document with CPF/CNPJ.
            document = next((text(doc) for doc, label in [(doc1,label1),(doc2,label2)] if text(label).upper() in {'CPF','CNPJ'} and text(doc)), '')
            result['beneficiaries'].append({'legacy_id': int(key), 'name': text(name), 'document': document})
            if supplier and int(supplier) > 0:
                links.add((int(key), int(supplier)))
        for beneficiary, supplier in rows('tblJuncaoFornecedorFavorecido', ['favorecidoID','fornecedorID']):
            if beneficiary and supplier and int(beneficiary)>0 and int(supplier)>0:
                links.add((int(beneficiary), int(supplier)))
        result['supplier_links'] = [{'beneficiary_legacy_id': b, 'supplier_legacy_id': s} for b,s in sorted(links)]
        banks = rows('T_Cadastro de Banco', ['bancoID','Nombanco','numbanco'])
        result['banks'] = [{'legacy_id': int(i), 'name': text(n), 'code': text(c)} for i,n,c in banks]
        result['payers'] = [{'legacy_id': int(i),'name':text(n)} for i,n in rows('tblPagador',['pagadorID','pagadorNome'])]
        result['cost_centers'] = [{'legacy_id':int(i),'name':text(n),'category':'ADMINISTRATIVE'} for i,n in rows('tblCentroDeCustoAdm',['CentroDeCustoAdmID','CentroDeCustoNome'])]
        result['cost_centers'] += [{'legacy_id':int(i),'name':text(n),'code':text(c),'category':'WORK'} for i,c,n in rows('tblCentroDeCustoObra',['id','codigocc','nomecc'])]
        result['cost_center_items'] = [{'legacy_id':int(i),'name':text(n),'cost_center_legacy_id':int(c),'cost_center_category':'ADMINISTRATIVE'} for i,c,n in rows('tblItemDoCentroDeCusto',['itemDoCentroDeCustoID','CentroDeCustoAdmID','itemDoCentroDeCustoNome'])]
        bank_keys = {}
        for bank in result['banks']:
            for label in {bank['name'].casefold(),bank['code'].casefold()} - {''}:
                bank_keys.setdefault(label, set()).add(bank['legacy_id'])
        result['bank_accounts'] = []
        beneficiary_ids = {row['legacy_id'] for row in result['beneficiaries']}
        accounts_skipped = {'sem_favorecido': [], 'favorecido_inexistente': []}
        accounts_read = 0
        for i,b,n,bank,branch,account,digit,kind,operation,pix_type,pix_key in rows('tblCadastroDeContas',['contabancariaID','favorecidoID','favorecidoNome','contabancariaBanco','contabancariaAgencia','contabancariaNumero','contabancariaDigito','contaBancariaTipo','contaBancariaOperacao','contabancariaChaveTipo','contabancariaChave']):
            accounts_read += 1
            try:
                beneficiary_id = int(b)
            except (TypeError, ValueError, OverflowError):
                beneficiary_id = None
            if beneficiary_id is None or beneficiary_id <= 0:
                accounts_skipped['sem_favorecido'].append(int(i))
                continue
            if beneficiary_id not in beneficiary_ids:
                accounts_skipped['favorecido_inexistente'].append(int(i))
                continue
            matches = bank_keys.get(text(bank).casefold(),set())
            result['bank_accounts'].append({'legacy_id':int(i),'beneficiary_legacy_id':beneficiary_id,'name':text(n) or f'Conta {i}','bank_label':text(bank),'bank_legacy_id':next(iter(matches)) if len(matches)==1 else None,'branch':text(branch),'account_number':text(account),'account_digit':text(digit),'account_type':text(kind),'operation':text(operation),'pix_type':text(pix_type),'pix_key':text(pix_key)})
    finally:
        conn.close()
    # Output includes confidential financial data. Create exclusively, never log values.
    fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd,'w',encoding='utf-8') as out:
        json.dump(result,out,ensure_ascii=False,indent=2)
    print({key: len(value) for key,value in result.items()})
    print('Contas bancarias lidas:', accounts_read)
    print('Contas bancarias exportadas:', len(result['bank_accounts']))
    for reason, ids in accounts_skipped.items():
        print(f'Contas pendentes ({reason}): {len(ids)}')
        if ids:
            print('IDs legados das contas para revisao local:', ', '.join(map(str, ids)))


if __name__ == '__main__':
    main()
