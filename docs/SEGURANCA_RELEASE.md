# Segurança de release: checksums SHA-256 e assinatura OpenPGP (P5-2)

`tools/sign_release.py` gera e confere os checksums SHA-256 dos artefatos de `release/` e, **somente quando você informa uma chave**, gera ou verifica uma assinatura OpenPGP. A ferramenta **não cria chaves**, não lê material de chave privada e não grava segredos no repositório.

## Artefatos cobertos

Extensão (`catalog_anchor-<versão>-extension.zip`), wheel (`catalog_anchor_blender-<versão>-py3-none-any.whl`) e SBOM CycloneDX (`*.cdx.json`, quando existir). Ver `docs/GIT_E_GITHUB.md` para o que sai do repositório de código e vai para a aba Releases.

## Checksums (não dependem de GPG)

```bash
python tools/sign_release.py checksums release -o release/SHA256SUMS.txt   # gera o arquivo
python tools/sign_release.py verify-checksums release/SHA256SUMS.txt       # confere os hashes
```

`tools/check_release.py release --write-checksums release/SHA256SUMS.txt` faz a mesma geração dentro do gate de release, com as auditorias de pacote. Um `SHA256SUMS.txt` defasado é erro até ser regenerado.

## Assinatura OpenPGP (exige o seu GPG e a sua chave)

```bash
python tools/sign_release.py sign release/catalog_anchor-1.2.0-extension.zip --key-id <SEU_FPR_OU_EMAIL>
python tools/sign_release.py verify release/catalog_anchor-1.2.0-extension.zip --trusted-fingerprint <SEU_FPR>
```

- `sign` grava `<arquivo>.asc` ao lado do arquivo. O `--key-id` aceita impressão digital hexadecimal (8 a 40 caracteres) ou o e-mail do UID da sua chave.
- `verify` procura `<arquivo>.asc` e, com `--trusted-fingerprint`, confere também a chave que assinou. Sem essa opção, a assinatura é válida mas a confiança na chave fica por sua conta.
- Gerar a chave é com você: `gpg --full-generate-key`. A ferramenta nunca executa essa etapa.

## Códigos de saída

| Código | Significado |
|---|---|
| 0 | OK |
| 1 | Falha de verificação (hash divergente, assinatura inválida, arquivo ausente do `SHA256SUMS`) |
| 2 | Uso incorreto (por exemplo, `sign` sem `--key-id`) |
| 3 | Erro de E/S |
| 4 | GPG indisponível: instale o GnuPG ou informe `--gpg` |

## Estado nesta rodada

- `verify-checksums` sobre `release/SHA256SUMS.txt`: 2 arquivos conferidos, todos os hashes conferem.
- `checksums` sobre `release/`: gerou os mesmos dois hashes do arquivo versionado.
- `sign` e `verify`: **não executados**. Não há chave do mantenedor neste ambiente e o GnuPG não está instalado. A rotina foi verificada só pelo caminho de erro (código 4) e de uso (código 2).
- Wheel: o artefato versionado está defasado em relação ao código (faltam os `locales/*.json` no pacote; o gate `release_freshness` reprova). `tools/build_wheel.py` só inclui os `package-data` declarados em `pyproject.toml`, e essa declaração está fora desta entrega. Regenerar antes dessa correção não resolve o gate. Depois dela, rode `python tools/build_wheel.py --output-dir release` e `python tools/sign_release.py checksums release -o release/SHA256SUMS.txt`.

## Como o usuário verifica um download

1. Baixar o ZIP, o wheel e o `SHA256SUMS.txt` da aba Releases.
2. Rodar `python tools/sign_release.py verify-checksums SHA256SUMS.txt` na pasta dos arquivos.
3. Se houver `.asc`, rodar `verify` com a impressão digital publicada pelo mantenedor.
