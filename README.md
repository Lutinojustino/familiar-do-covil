# Familiar do Covil 🦉

Bot de Discord do servidor **Covil do Lutino**, criado para apoiar a
comunidade e as lives do Lutino Mago Caótico.

Escrito em **Python, sem dependências externas**, usando a API REST do
Discord com polling, retry com espera em limite de requisições (429) e
tolerância a falhas transitórias de rede — uma rodada ruim não derruba
o bot.

## O que ele faz

- **Comandos:** `!ajuda`, `!live`, `!pix`, `!clipagem`, `!redes`,
  `!regras`, `!fila entrar|sair|ver`, `!fila chamar|limpar` (moderação)
  e `!so canal` (moderação)
- **Boas-vindas** para quem entra no servidor, com cargo automático
- **Moderação básica:** apaga convites de outros servidores e menções
  em massa de quem não é da moderação
- **Anúncios:** arquivos JSON colocados em `outbox/` são publicados no
  canal indicado (live, cortes novos) e movidos para `sent/` com o ID
  da mensagem, ou para `failed/` com o erro
- **Estado da live** em `state/live_status.json`, que alimenta o
  comando `!live`

## Como rodar

1. Crie uma aplicação no
   [Discord Developer Portal](https://discord.com/developers/applications)
   e ative os intents **Server Members** e **Message Content**.
2. Copie `config.example.json` para `config.json` e preencha com os
   dados do seu servidor. O `config.json` fica fora do Git.
3. Defina o token na variável de ambiente — nunca grave o token em
   arquivo do repositório:

   ```bash
   export DISCORD_BOT_TOKEN="seu-token-aqui"
   ```

4. Valide a configuração e inicie:

   ```bash
   python3 bot.py --check
   python3 bot.py
   ```

O cargo do bot precisa ficar **acima** do cargo de boas-vindas na lista
de cargos do servidor para conseguir atribuí-lo.

## Testes

```bash
python3 test_bot.py
```

Os testes cobrem as funções puras (normalização de nomes de canais e
cargos, leitura de comandos, detecção de convites e a fila de
participantes) sem conectar no Discord.

## Segurança

- Token somente por variável de ambiente, fora do código e do Git
- Sem permissão de Administrador: o convite pede apenas Ver Canais,
  Enviar Mensagens, Incorporar Links, Ler Histórico, Gerenciar
  Mensagens, Gerenciar Cargos, Mencionar @everyone e Adicionar Reações
- Requisições autenticadas recusam redirecionamento
