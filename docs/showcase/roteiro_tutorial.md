# Roteiro de tutorial curto: "Passo N – título" (P7-1, P7-5)

Modelo para vídeos verticais de 720 × 1280, 30 fps, de até 30 s, no formato dos tutoriais de exportação do
Catalog Anchor. Cada passo ocupa um trecho do vídeo com o rótulo sobre o viewport e uma legenda curta. O último
bloco é o cartão final padronizado.

## Estrutura

| Trecho | Duração | Conteúdo | Como gerar |
|---|---|---|---|
| Abertura | 2 s | Título do tutorial e o asset | `reveal --mode clay` (modelo cinza → render) |
| Passo 1 | 4 a 6 s | Rótulo `Passo 1 – título` no canto e a ação na viewport | `still --label "Passo 1 – Título"` como quadro de verificação |
| Passo 2 … N | 4 a 6 s cada | Mesmo padrão, um passo por bloco | `step-label N "título"` gera o texto |
| Cartão final | 2 s | Marca, subtítulo e chamada | `end-card --locale pt_BR --cta "..."` |

Regras do template:

- Rótulo no formato `Passo N – título`: `N` de 1 a 99; título com até 80 caracteres, sem quebra de linha.
- Uma ideia por passo. O texto da legenda não repete o rótulo.
- Legendas (política padrão de `core/captions.py`): até 2 linhas de 42 caracteres, de 0,833 s a 7 s, no máximo
  17 caracteres por segundo e 83 ms de intervalo entre legendas.
- O cartão final não tem dados pessoais nem contatos. A chamada é texto curto (até 80 caracteres).

## Roteiro de exemplo (legendas em `catalog-anchor-captions`)

```json
{
  "format": "catalog-anchor-captions",
  "version": 1,
  "language": "pt-BR",
  "title": "Exportar um asset para o Godot",
  "captions": [
    {"start_ms": 2000, "end_ms": 6000, "text": "Selecione o asset e abra o painel."},
    {"start_ms": 6500, "end_ms": 11000, "text": "Escolha o perfil Godot 4.x e valide."},
    {"start_ms": 11500, "end_ms": 16000, "text": "Exporte: o manifesto guarda os hashes."}
  ]
}
```

`python tools/showcase.py captions roteiro.json --output-dir <pasta> --basename godot` valida o roteiro e grava
`godot.srt` e `godot.captions.json`.

## Arquivos de apoio

- `python tools/showcase.py step-label 1 "Abrir o painel"` imprime o rótulo.
- O `.blend` de template é gerado com `template --output <arquivo.blend>` (ver `docs/showcase/README.md`).
- Os quadros de verificação e o cartão final são PNG de 720 × 1280.
