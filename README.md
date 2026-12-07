# O Contador

Bot de Discord que gerencia uma brincadeira de contagem ("contandos") em tópicos chamados `contando <numeral romano>`.

## Regras do jogo
- Cada mensagem deve ser **só** o próximo número, começando em 1. Qualquer outra coisa leva ❌.
- A mesma pessoa não pode mandar dois números seguidos (❌).
- Mensagem errada **não** zera a contagem nem renova o prazo; só números válidos contam.
- Quem erra pode **editar** a mensagem para o número certo (se ninguém contou depois): o ❌ sai e a contagem segue.
- Se o último número válido for **apagado**, o bot relê o tópico e volta a contagem.
- **24h sem número válido** → o contando morre: quem mandou o último número ganha esse número em pontos,
  o tópico é trancado e aparece um botão para criar o próximo (`contando <próximo romano>`).
- Se o bot ficar offline, ao voltar ele processa o que foi enviado nesse meio-tempo.

## Reações
| Emoji | Quando |
|---|---|
| ❌ | Mensagem inválida |
| 🪞 | Palíndromo de 2+ dígitos (11, 22, 101…) |
| 💎 | Número primo |
| 🔢 | Só dígitos 0 e 1 (1, 10, 11, 100…) |
| 📈 / 📉 | Sequência crescente / decrescente acima de 100 (123, 4321…) |
| 🏆 | Passou o maior contando anterior do servidor |
| 👑 | Passou um recorde fixo (`LEGEND_RECORD` em `bot.py`) |

## Placar
Um tópico `placar` trancado, com uma mensagem que o bot edita sozinho:
- **🏆 Placar da contagem**: pontos, últimos jogos e jogo atual;
- **📊 Placar de especiais**: tabela com quantos 🪞💎🔢📈📉 cada pessoa contou;
- **❌ Placar de erros**: quantos erros cada pessoa cometeu.

O bot também mostra o contando atual e uma barra de vida com o tempo restante na atividade,
e o link do contando atual na descrição do perfil.

## Instalação
Requer Python 3.11+.

```bash
git clone https://github.com/ignis-iso/contador-bot.git
cd contador-bot
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env   # e coloque o token do bot
.venv/bin/python bot.py
```

No [portal de desenvolvedores do Discord](https://discord.com/developers/applications), aba **Bot**:
ative **Message Content Intent** e gere o token em **Reset Token**.

Permissões necessárias ao convidar (`scope=bot applications.commands`, `permissions=326417599552`):
Ver canais, Enviar mensagens, Enviar mensagens em tópicos, Criar tópicos públicos, Gerenciar tópicos,
Ler histórico de mensagens, Adicionar reações e Inserir links.

### Rodando como serviço (systemd, usuário)
```bash
cp deploy/contador-bot.service ~/.config/systemd/user/
systemctl --user enable --now contador-bot
sudo loginctl enable-linger "$USER"   # opcional: rodar sem sessão aberta
```
O serviço espera o projeto em `~/contador-bot`; ajuste o caminho no arquivo se for outro.

## Primeiro uso
1. `/contador adotar topico:#contando I` — adota um tópico existente (ou crie um chamado `contando I`).
2. `/contador placar` — cria o tópico de placar.
3. Opcional: `/contador importar` para jogos que já terminaram antes do bot.

## Comandos (exigem "Gerenciar tópicos")
| Comando | O que faz |
|---|---|
| `/contador adotar topico:` | Usa um tópico existente como jogo atual e relê o histórico |
| `/contador importar topico:` | Contabiliza um jogo já encerrado |
| `/contador marcar [numero] [todos]` | Põe as reações especiais que faltam (atual, `numero:1`, ou todos) |
| `/contador ressincronizar` | Relê o contando atual e corrige contagem e reações |
| `/contador recontar` | Refaz especiais e erros de cada pessoa relendo todos os contandos |
| `/contador placar [canal]` | Cria o tópico de placar |
| `/contador pontos usuario quantidade [modo]` | Soma ou define pontos |
| `/contador status` | Contagem atual e quando o prazo vence |
| `/contador encerrar` | Encerra o jogo agora e dá os pontos |
| `/contador trancar` / `destrancar` | Tranca/destranca um tópico |

## Configuração (`.env`)
| Variável | Padrão | Descrição |
|---|---|---|
| `DISCORD_TOKEN` | — | Token do bot |
| `CONTADOR_HORAS` | `24` | Horas sem contagem até o jogo acabar |

O estado (jogo atual, pontos, estatísticas) fica em `state.json`, criado automaticamente.

## Arquivos
- `bot.py` — o bot (eventos, placar, comandos)
- `game.py` — regras puras: validação, numerais romanos, primos, palíndromos, sequências
- `docs/` — [termos de serviço](docs/termos.md) e [política de privacidade](docs/privacidade.md)
