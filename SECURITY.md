# Política de segurança

## Escopo

O Catalog Anchor opera sobre arquivos `.blend`, caminhos do sistema de arquivos e dados de assets 3D. Problemas de segurança relevantes incluem traversal de caminhos, sobrescrita não autorizada, leitura/publicação de recursos fora do staging, execução inesperada de comandos e corrupção de arquivos durante o commit.

## Como reportar

Não publique detalhes de uma vulnerabilidade explorável em uma issue pública. Use o recurso **Private vulnerability reporting / Security Advisories** do repositório GitHub que hospedar o projeto. Inclua versão afetada, sistema operacional, versão Blender, passos mínimos para reproduzir e impacto observado. Não anexe projetos confidenciais sem sanitização.

## Princípios de mitigação

- Saídas são resolvidas dentro do diretório escolhido.
- Recursos glTF relativos que escapem da pasta de staging são rejeitados.
- Sobrescrita é desativada por padrão.
- Exportação utiliza staging e rollback para falhas capturáveis.
- Arquivos gerados são verificados antes da publicação.
- A extensão não necessita de permissões de rede.

## Limites

O rollback não é transação durável contra perda de energia, falha física do dispositivo ou corrupção de filesystem. O preflight glTF não substitui o Khronos Validator. Reporte problemas mesmo quando o impacto ainda não estiver claro.
