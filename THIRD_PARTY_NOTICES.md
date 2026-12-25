# Third-Party Notices

This project includes third-party materials under their respective licenses.
The original copyright notices and license texts are reproduced below as
required by those licenses.

---

## Prism UI (`@llm011/prism-ui@0.0.1`)

The shared Web/Desktop UI adapters use the published `@llm011/prism-ui` package
(including its MIT-licensed `@base-ui/react` dependency). The package and its
runtime third-party notices are distributed through npm; the bundled notice
file is also available in `node_modules/@llm011/prism-ui/dist/THIRD-PARTY-NOTICES.txt`.

```
MIT License

Copyright (c) 2026 Prism UI contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

---

## Chart.js (`ethan/defaults/ui-templates/vendor/chart.umd.js`)

The interactive chart UI template (`ethan/defaults/ui-templates/chart.html`)
vendors the official Chart.js UMD build (v4.4.7) locally and inlines it into
the served HTML at build/read time, so the iframe no longer loads Chart.js
from jsDelivr or any other CDN. The vendored file is unmodified apart from
being embedded via the template include mechanism.

Chart.js is released under the MIT License:

```
MIT License

Copyright (c) 2024 Chart.js Contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

---

## Article to Video Optional Runtime Dependencies

The built-in `article-to-video` skill contains original Ethan orchestration and
Open Motion template code. It does not vendor the following libraries; they are
installed on demand from their package registries and remain under their own
licenses:

- [`edge-tts`](https://github.com/rany2/edge-tts) — LGPL-3.0 for the main
  library, with its SRT composer under MIT. It connects to Microsoft Edge's
  online text-to-speech service and is not an Azure service-level agreement.
- `ethan-tts` (optional local backend, user-installed; not bundled or vendored
  by Ethan) — runs the Qwen3-TTS model locally through `mlx-audio`. The pipeline
  only shells out to its `ethan-tts` CLI and never redistributes its code or
  model weights.
- [`@open-motion/core`](https://github.com/jsongo/open-motion) — MIT License.
  Programmatic video engine for React developers, used to render motion graphics.
- [`playwright`](https://github.com/microsoft/playwright) — Apache-2.0 License.
  Used by `@open-motion/renderer` for frame-by-frame screenshot capture.

The exact JavaScript dependency versions are recorded in
`ethan/defaults/skills/article-to-video/assets/open-motion-template/package.json`
and its `pnpm-lock.yaml`. Optional Python/CLI runtimes are resolved by their
installation paths; that JavaScript lockfile does not pin them. Installed
package distributions include their own license texts.

---

## Lark CLI Skills (`larksuite/cli`)

The Feishu/Lark skill documents under `ethan/defaults/skills/` whose names begin
with `lark-` (e.g. `lark-im`, `lark-doc`, `lark-shared`) are derived from the
`skills/` directory of the [`larksuite/cli`](https://github.com/larksuite/cli)
project. These files have been modified for use within this project (e.g. added
`trigger` fields, authorization-flow guidance, and Ethan-specific helper script
references), but substantial portions of the original documentation are retained.

Original work licensed under the MIT License:

```
MIT License

Copyright (c) 2026 Lark Technologies Pte. Ltd.

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
