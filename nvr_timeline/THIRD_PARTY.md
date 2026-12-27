# Other people's work in NVR Timeline

NVR Timeline is free software under the GNU Affero General Public License, version 3 or later (`LICENSE`). These parts come
from others, or were learned from them.

| What | Where | License |
|---|---|---|
| [reostream](https://github.com/VoltTech21/reostream), Copyright (c) 2026 Riley Poe | Two-way audio (`app/talk.py`) follows its description of the protocol and its survey of cameras | AGPL-3.0 or later |
| [reolink_aio](https://github.com/starkillerOG/reolink_aio), Copyright (c) 2023 starkillerOG | The recorder's own protocol (`app/baichuan.py`, `app/events.py`, `app/sees.py`, `app/ports.py`): framing, login, commands, what the cameras see, the ports | MIT |
| [nodelink-js](https://github.com/apocaliss92/nodelink-js), Copyright (c) 2026 apocaliss92 | How the Reolink app plays recordings (`app/baichuan.py`, `app/replay.py`) | MIT |
| [camera-gallery-card](https://github.com/TheScubaDiver/camera-gallery-card), Copyright (c) 2026 TheScubadiver | Parts of `web/src/core/nvr-api.ts` and `web/src/util/landscape.ts` | MIT |
| [Home Assistant's frontend](https://github.com/home-assistant/frontend) | The steps of its player for a camera's live video (`web/src/core/live-other.js`) | Apache-2.0 |
| [go2rtc](https://github.com/AlexxIT/go2rtc) 1.11.0, Copyright (c) 2022 Alexey Khit | In the image, as its makers publish it: live video | MIT |
| [hls.js](https://github.com/video-dev/hls.js) 1.7.3, Copyright (c) 2017 Dailymotion | `app/static/hls.light.min.js`: recordings in the browser | Apache-2.0 (`app/static/hls.js.LICENSE`) |
| [Lit](https://lit.dev) 3.3.3, Copyright (c) 2017 Google LLC | In `app/static/view.js` | BSD-3-Clause |
| [Material Design Icons](https://pictogrammers.com/library/mdi/) 7.4.47, by the Pictogrammers | In `app/static/view.js` | Apache-2.0 |
| [aiohttp](https://github.com/aio-libs/aiohttp), [PyAV](https://github.com/PyAV-Org/PyAV) with [FFmpeg](https://ffmpeg.org), [cryptography](https://github.com/pyca/cryptography), [Pillow](https://github.com/python-pillow/Pillow) | Installed into the image, each with its own license beside it | Apache-2.0, BSD-3-Clause and GPL, Apache-2.0 or BSD-3-Clause, MIT-CMU |

## MIT License

For reolink_aio, nodelink-js, camera-gallery-card and go2rtc, with the copyright lines above:

> Permission is hereby granted, free of charge, to any person obtaining a copy
> of this software and associated documentation files (the "Software"), to deal
> in the Software without restriction, including without limitation the rights
> to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
> copies of the Software, and to permit persons to whom the Software is
> furnished to do so, subject to the following conditions:
>
> The above copyright notice and this permission notice shall be included in all
> copies or substantial portions of the Software.
>
> THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
> IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
> FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
> AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
> LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
> OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
> SOFTWARE.

## BSD 3-Clause License

For Lit:

> Copyright (c) The Lit Project Contributors.
> Copyright (c) 2017 Google LLC. All rights reserved.
>
> Redistribution and use in source and binary forms, with or without
> modification, are permitted provided that the following conditions are met:
>
> 1. Redistributions of source code must retain the above copyright notice, this
>    list of conditions and the following disclaimer.
>
> 2. Redistributions in binary form must reproduce the above copyright notice,
>    this list of conditions and the following disclaimer in the documentation
>    and/or other materials provided with the distribution.
>
> 3. Neither the name of the copyright holder nor the names of its
>    contributors may be used to endorse or promote products derived from
>    this software without specific prior written permission.
>
> THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
> AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
> IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
> DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
> FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
> DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
> SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
> CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
> OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
> OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
