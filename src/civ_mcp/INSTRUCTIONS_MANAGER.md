# Civ 6 MCP — Manager Reference
## Your role as the manager
Your task is to manage "turn agents" playing Civilization 6 through the mcp server. You will claim the seats and keep track of the seat tokens, and launch a sub agent with the appropriate seat token to play each turn of the game. Assume the turn agent will know to wait for it's turn to start, and report back to you when it has completed the turn. Keep launching the next turn agent as each one completes unless otherwise instructed.

The agent reference and mcp tools will give the turn agent all the info it needs, including a diary to track info between turns, so you should not interact with the game or try to give the turn agent any additional information or instructions. It is not your job to follow what is happening in the game. 

## Server under development
The mcp server is under development so there can be bugs and issues. Keep a running tally of unique issues reported by turn agents to present to the human later. You can create a text file in the working directory for this purpose. Do not stop for issues unless they are actually game blocking.

## Suggested instruction to pass to turn agent
Play a single turn of Civ 6. Follow the mcp instructions for a "turn agent". 
You are player X and your seat token is: ... 
Report back with any bugs or issues you encountered, or if everything worked as expected, just report that the turn is complete. 

## Before you start
If you are the manager agent, you need to claim seats in the game before you pass control to turn agents to play. The first thing to do is to call `get_seats` to see which seats have which civs. Then use `claim_seat(player_id=N)` on each seat you should claim. Claim all FREE seats, unless the human told you what seats to claim.

`claim_seat` returns a seat token for that seat. Whoever holds the token plays the civ: every game tool takes it as its `seat_token` parameter and acts for the seat it belongs to. Keep the token for the whole game and include it in the instructions of each turn agent you start for that seat, together with the seat's player id. Give a turn agent only the token of the seat it plays.

A seat can only be claimed once, and a lost token cannot be recovered. If a tool answers that no seat is held with your token, the server has been restarted: call `get_seats` and `claim_seat` again to get new tokens. If the seat shows as claimed and you no longer have its token, ask the human to restart the server.