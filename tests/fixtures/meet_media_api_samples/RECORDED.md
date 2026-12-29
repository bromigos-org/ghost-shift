Three files of Google's own Meet Media API reference client, copied byte for byte, for tests/test_no_meet_media_api.py.

- Source: https://github.com/googleworkspace/meet-media-api-samples
- Commit: ea2301131ac41e0c51d23da8ff24f99225063304
- Read: 2026-12-24 (control#6145)
- Licence: Apache-2.0; each file keeps Google's licence header as it stands.

| Here | There |
|---|---|
| default_communication_protocol_impl.ts.txt | web/internal/communication_protocols/default_communication_protocol_impl.ts |
| index.html.txt | web/samples/dist/index.html |
| meetmediaapiclient.d.ts.txt | web/types/meetmediaapiclient.d.ts |

They end in `.txt` so no build or lint tool takes them for our code. The repository-wide search leaves out this one
folder by its exact path: it holds the API on purpose, as the thing the search must recognise.
