# Changelog

Versions up to 0.6.1 are from the original project,
[rettelx/HA-RTS-Gateway](https://github.com/rettelx/HA-RTS-Gateway/releases).

## 0.7.1

- Fixed blinds staying unavailable after a restart when the transmitter
  has no record of its last command, for example because it was offline
  when Home Assistant shut down.

## 0.7.0

First version of this fork, based on the original 0.6.1.

- On a Broadlink transmitter, each press is sent under all 16 key values,
  so motors that check the key respond every time.
- Both cover arrows stay usable whatever the estimated position.
