# Notices

## Star Citizen SDK schemas

These files come from the [Star Citizen SDK](https://github.com/cig-oss/starcitizen-sdk)
(release `sc-5.0.4`, commit `6142464`, telemetry schema `sc.game.telemetry.v1`):

| File | Changes |
|---|---|
| `proto/sc/game/telemetry/v1/api.proto` | None. Copied as is. |
| `proto/sc/game/telemetry/v1/types.proto` | None. Copied as is. |
| `src/cockpit2mqtt/_gen/sc/**` | Python code generated from the two files above by `tools/gen_proto.py` (grpcio-tools). A header comment is added. |

They are licensed under the **Star Citizen Developer Terms and Licence**, included in
[`LICENSE-RSI.txt`](LICENSE-RSI.txt). Recipients take their licence for these files
directly from RSI. No game artwork, icons or logos are included in this project.

## Everything else

The rest of the project is MIT licensed, see [`LICENSE`](LICENSE).

## Trademarks

Star Citizen, Squadron 42, Roberts Space Industries and Cloud Imperium are
trademarks of Cloud Imperium Games. cockpit2mqtt only describes compatibility with
them in plain text.

This project is unofficial and independent. It is neither endorsed nor supported by
Roberts Space Industries or Cloud Imperium Games.
