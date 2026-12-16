# Git e GitHub — Catalog Anchor

## O que acompanha esta entrega

- `.git/`: repositório Git local recém-inicializado para a árvore Catalog Anchor entregue.
- `.github/`: automação de CI, Dependabot, modelo de pull request e modelos de issues.
- `.gitignore`: regras para não versionar caches, ambientes virtuais e artefatos temporários.

## Limite de proveniência do histórico

O arquivo `Projeto.rar` originalmente recebido nesta conversa contém `.gitignore`, mas não contém uma pasta `.git/` nem `.github/`. Por isso, não havia commits, branches, tags, remotos ou workflows originais que pudessem ser recuperados. O `.git/` incluído nesta entrega foi inicializado novamente a partir da árvore Catalog Anchor 1.2.0; ele não representa nem restaura o histórico Git anterior do usuário. Nenhum remote foi inventado ou configurado.

Ao abrir esta pasta no GitHub Desktop, o estado inicial pode aparecer como arquivos ainda não commitados. Revise as alterações, faça o primeiro commit e configure o remote do repositório GitHub correto.

## CI

`.github/workflows/ci.yml` executa uma matriz host em Python 3.11–3.14, instala o extra `dev`, roda o quality gate, constrói as distribuições Python, empacota a extensão e verifica o layout do ZIP.

A CI host não finge possuir Blender, Unreal, Unity ou Godot. Os testes de runtime do Blender e os testes de importação das engines continuam exigindo runners/instalações reais e devem ser registrados separadamente.

## Atualização de dependências

`.github/dependabot.yml` verifica mensalmente dependências Python e versões de GitHub Actions. Pull requests usam `.github/pull_request_template.md`; issues usam os modelos em `.github/ISSUE_TEMPLATE/`.

## Empacotamento

O empacotador exclui `.git/` por padrão, para gerar um snapshot-fonte convencional. Para um pacote local de transferência que contenha o repositório Git, use:

```bash
python tools/package_project.py --include-git --output ../Catalog-Anchor-1.2.0-COM-GIT-E-GITHUB.zip
```

Esse modo inclui metadados Git locais e pode aumentar o tamanho do ZIP. Não compartilhe o diretório `.git/` publicamente sem verificar se ele contém informações privadas; esta nova inicialização não configura remotes, mas um repositório de usuário pode conter URLs, hooks ou dados locais.

## Binários grandes e Git LFS (P0-5)

Estado atual da árvore (nada foi apagado nesta etapa):

- `research/source_archive/Blender.rar` (≈11 MB): acervo bruto da pesquisa; o hash fica em `research/source_archive/SHA256SUMS.txt`.
- `release/catalog_anchor-1.2.0-extension.zip` e `release/catalog_anchor_blender-1.2.0-py3-none-any.whl`: artefatos regeneráveis. O `.gitignore` agora os exclui (`/release/*.zip`, `/release/*.whl`); `release/SHA256SUMS.txt` continua versionado.
- `research/papers/*.pdf`, `.blend`, `.png`, `.mp4` e demais mídias grandes: `.gitattributes` os envia ao Git LFS (`filter=lfs`).

Antes do primeiro commit, com o remote já criado (o plano prevê o repositório no GitHub; nenhum remote foi configurado aqui):

```bash
# 1. Instalar o Git LFS na máquina (uma vez) e ativar nos hooks do repositório
git lfs install

# 2. Conferir que os padrões LFS foram reconhecidos
git check-attr filter -- research/source_archive/Blender.rar release/catalog_anchor-1.2.0-extension.zip

# 3. Tirar do índice os artefatos regeneráveis (o arquivo continua no disco; nada é apagado)
git rm --cached --ignore-unmatch release/catalog_anchor-1.2.0-extension.zip release/catalog_anchor_blender-1.2.0-py3-none-any.whl

# 4. Escolher para o Blender.rar: (a) manter no repositório via LFS ou (b) anexar ao GitHub Release e remover do índice
git lfs track "research/source_archive/*.rar"          # opção (a): nada a fazer além de conferir
git rm --cached --ignore-unmatch research/source_archive/Blender.rar   # opção (b)

# 5. Conferir o que foi para o LFS e o que ficou como blob comum
git lfs ls-files
git add .gitattributes .gitignore
git commit -m "Configura Git LFS e exclui artefatos regeneráveis do índice"
```

Se o repositório **ainda não tiver sido publicado** e você quiser que o histórico também deixe de conter os binários grandes, há a reescrita de histórico com `git lfs migrate`. Ela altera todos os commits; só faça antes do primeiro `git push` (depois disso exige force-push e coordenação com quem já clonou):

```bash
git lfs migrate import --include="*.rar,*.zip,*.whl,*.pdf" --everything
```

Para os artefatos de release, a forma usual é publicar o ZIP, o wheel e o `SHA256SUMS.txt` na aba **Releases** do GitHub, e manter no repositório só o `SHA256SUMS.txt` e as instruções de regeneração de `release/README.md`. Verificação do download: `python tools/check_release.py release --write-checksums` gera o arquivo; `python tools/sign_release.py verify-checksums release/SHA256SUMS.txt` confere os hashes (ver `docs/SEGURANCA_RELEASE.md`).
