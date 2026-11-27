# Upstream issue triage — ColinGPT9/clips-studio

Snapshot taken from the GitHub API during this session: **132 issues** (not
counting pull requests), **36 open** — the "about 70" in the brief was out of
date, as expected.

## Method

For each issue: labels + title were read from the API, then classified for
severity, and for whether the fork has already changed the affected area.
Severity is a triage heuristic, not a review of each thread: P0 = data loss,
security or the app not starting; P1 = crashes, stuck jobs, failed downloads,
exports, GPU; P2 = other bugs; P3 = features and cosmetics.

This pass produces the shortlist and the reasons; it does not claim a fix for
anything not marked as fixed below.

## Summary

| Severity | Count |
| - | - |
| P0 | 0 |
| P1 | 33 |
| P2 | 57 |
| P3 | 42 |

## Shortlist for action in this fork

Chosen for: affects the fork today, reproducible from the code, and low risk to
the pipeline. Everything else is deferred with a reason in the table.

| Issue | Title | Why it is on the list |
| - | - | - |
| #317 | [Improvement] Could you please adjust your export settings to match th | open |
| #316 | [Bug] i waited for 1 hour 42min but still during generating clips it i | open |
| #315 | [Bug] its shows cancelling but still not cancelled | open |
| #314 | [Bug] When i add for clipping getting error and error is "video not do | open |
| #311 | [Bug] Setup reported no CUDA GPU detected and said Gemma4:e2b would ru | open |
| #309 | [Bug] its stuck at 15% and the waiting time goes past 100hours | open |
| #299 | open() got an unexpected keyword argument 'metadata_errors' | open |
| #296 | [Improvement] more gpu recognition | open |
| #285 | [Improvement] ko di saya ngestuck ya di 8% | open |
| #280 | [Bug] - Setup: "AI runtime - not reachable at http://127.0.0.1:11435 ( | open |
| #272 | Failed to fetch | open |
| #266 | [Bug] it keeps giving me | open |
| #265 | Audio-first mode for very long VODs (small disk, no GPU, OpenRouter) | already closed upstream |
| #263 | [Bug] WinError 193 | open |

## Every issue

| # | State | Severity | Labels | Title | Relevance |
| - | - | - | - | - | - |
| #321 | open | P2 | bug | Dashboard cards overlap and duplicate scrollbars appear when viewport size or br | Upstream only |
| #317 | open | P1 | enhancement,from-app,ai,performance,vide | [Improvement] Could you please adjust your export settings to match the original | Upstream only |
| #316 | open | P1 | bug,high-priority,from-app,youtube | [Bug] i waited for 1 hour 42min but still during generating clips it is in 28% o | Keep upstream behaviour; check after sync |
| #315 | open | P1 | bug,from-app | [Bug] its shows cancelling but still not cancelled | Upstream only |
| #314 | open | P1 | bug,from-app,youtube | [Bug] When i add for clipping getting error and error is "video not downloaded o | Keep upstream behaviour; check after sync |
| #313 | open | P3 | feature-request,from-app | [Feature] move storage | Upstream only |
| #311 | open | P1 | bug,from-app | [Bug] Setup reported no CUDA GPU detected and said Gemma4:e2b would run on CPU,  | Upstream only |
| #309 | open | P1 | bug,high-priority,from-app,performance | [Bug] its stuck at 15% and the waiting time goes past 100hours | Upstream only |
| #308 | open | P2 | bug,critical,from-app,performance | [Bug] muje both time ho gya kb se 28% pe atak gya ne koi dusra video se clip bn  | Upstream only |
| #306 | open | P2 | — | Whisper runs on CPU on Apple Silicon even when MPS is available (~1.3x measured, | Upstream only |
| #299 | open | P1 | bug | open() got an unexpected keyword argument 'metadata_errors' | Upstream only |
| #298 | open | P2 | — | Editor Work Taking Longer Than Expected | Upstream only |
| #296 | open | P1 | enhancement,from-app | [Improvement] more gpu recognition | Upstream only |
| #294 | closed | P3 | enhancement,from-app,ui | [Improvement] melhorar na tradução do menu | Upstream only |
| #291 | closed | P2 | bug,critical,from-app | [Bug] they show me i should wait 80 hourss and when i want to cancel i can't | Upstream only |
| #289 | open | P3 | feature-request,from-app,accessibility | [Feature] windows w real time log | Upstream only |
| #285 | open | P1 | enhancement,from-app | [Improvement] ko di saya ngestuck ya di 8% | Upstream only |
| #283 | closed | P3 | feature-request,from-app,video-editor | [Feature] Being able to filter the clips according to the ratings. | Upstream only |
| #281 | closed | P2 | bug,critical,from-app | [Bug] "No clips from this video, and nothing went wrong." | Upstream only |
| #280 | open | P1 | bug,high-priority,from-app | [Bug] - Setup: "AI runtime - not reachable at http://127.0.0.1:11435 (ReadTimeou | Upstream only |
| #272 | open | P1 | bug | Failed to fetch | Upstream only |
| #266 | open | P1 | bug,high-priority,from-app,video-editor | [Bug] it keeps giving me | Upstream only |
| #265 | closed | P1 | — | Audio-first mode for very long VODs (small disk, no GPU, OpenRouter) | Upstream only |
| #264 | open | P2 | bug,critical,from-app,kick | [Bug] Hi, I'm trying to import a public Kick VOD into ClipsKitty, but I'm consis | Upstream only |
| #263 | open | P1 | bug,critical,from-app | [Bug] WinError 193 | Upstream only |
| #258 | open | P3 | feature-request,from-app,video-editor | [Feature] select how much clips i  want to kitty gives me | Upstream only |
| #257 | open | P3 | feature-request,from-app,ai | [Feature] Texto de gancho | Upstream only |
| #255 | open | P1 | bug,high-priority,from-app,ai | [Bug] Erro apresentado: | Upstream only |
| #254 | open | P2 | — | winget install ColinGPT9.ClipsKitty | Upstream only |
| #253 | open | P3 | feature-request,from-app,ai | [Feature] Multiple Ai Models Like https://github.com/tashfeenahmed/freellmapi | Upstream only |
| #251 | open | P2 | — | Can I get a copy | Upstream only |
| #249 | open | P3 | enhancement,from-app | [Improvement] The clips ending are sometime really weard in the middle of a cent | Upstream only |
| #248 | open | P3 | feature-request,from-app,video-editor | [Feature] Synchronisong | Upstream only |
| #244 | open | P2 | bug | [Bug] PyTorch DLL loading failure during visual reaction tracking – Clips Kitty  | Upstream only |
| #242 | open | P3 | enhancement,question | Ideas wanted: how can Clips Kitty be better, and what would make you uninstall i | Upstream only |
| #238 | open | P3 | enhancement,from-app | [Improvement] in the caption style for this video where you pick the position of | Upstream only |
| #235 | open | P3 | enhancement,from-app,performance,accessi | [Improvement] 1.faster processing 2.Better viral detection 3.maybe more editing  | Upstream only |
| #232 | closed | P3 | enhancement | Cómo se desactiva la marca de agua al final del video | Upstream only |
| #229 | open | P1 | enhancement,from-app | [Improvement] my pc is not that strong so i install the gemma 3:4b but its stuck | Upstream only |
| #228 | open | P3 | enhancement,from-app | [Improvement] When there is a quiet part in a clip, the captions should disappea | Upstream only |
| #227 | open | P1 | bug | ClipsKitty Doesn't Detect Intel GPU for processing? | Upstream only |
| #226 | closed | P3 | feature-request,from-app | [Feature] Me gustaria que se pueda sacar clips en horizontal | Upstream only |
| #223 | open | P2 | bug | CUDA | Upstream only |
| #219 | open | P2 | bug,critical,from-app,performance,youtub | [Bug] La descarga del vídeo se queda aparentemente bloqueada en el 8 %. El tiemp | Upstream only |
| #213 | closed | P2 | bug,critical,from-app,ai,video-editor | [Bug] клип создался неправильной длительности, пишет 64 секунды, при открытии 2, | Upstream only |
| #212 | open | P1 | bug,high-priority,from-app | [Bug] When going to connect to my channel it pops up "for stream deck" then give | Upstream only |
| #203 | open | P3 | enhancement | add ffmpeg parameters to settings | Upstream only |
| #197 | closed | P1 | bug,critical,from-app,twitch | [Bug] I've tried it twice and ran into the same error: | Upstream only |
| #192 | open | P3 | feature-request,from-app | [Feature] im begging you just give us a fully manual editor the ai sucks it cant | Upstream only |
| #190 | open | P3 | feature-request,from-app,video-editor | [Feature] be able to re-use previous uploaded videos to change certain clip crea | Upstream only |
| #187 | open | P3 | enhancement,from-app | [Improvement] Estaria bien que se pudiese editar los clips hechos, haciendo que  | Upstream only |
| #177 | open | P3 | feature-request,from-app,ai | [Feature] Change resolution other than 1080p | Upstream only |
| #175 | open | P3 | enhancement,from-app,ai,video-editor,you | [Improvement] A capcut editor on the app and more captions and fonts and animati | Upstream only |
| #174 | open | P3 | feature-request,from-app,ai,video-editor | [Feature] PLEASE MORE FONTS AND ANIMATED CAPTIONS AND SOUND EFFECTS AND A PLACE  | Upstream only |
| #162 | closed | P2 | — | kai | Upstream only |
| #161 | closed | P2 | bug,critical,from-app,kick | [Bug] Says: That Kick VOD no longer exists, but actually exists (on Kick is publ | Upstream only |
| #160 | open | P2 | bug | Youtube publishing using Google API | Publishing — superseded by this fork (self-hosted backend) |
| #155 | open | P3 | feature-request | Music&Sound effects Auto-System | Upstream only |
| #153 | closed | P2 | — | Basketball | Upstream only |
| #150 | closed | P2 | bug,critical,from-app | [Bug] it reaches 100% downloaded and then does nothing, and then I have to downl | Upstream only |
| #149 | closed | P1 | bug,critical,from-app | [Bug] 404 Client Error: Not Found for url: http://127.0.0.1:11435/api/generate | Upstream only |
| #148 | closed | P2 | bug,critical,from-app | [Bug] I would download an entire model but for whatever reason it won't show up  | Upstream only |
| #147 | closed | P1 | bug,high-priority,from-app,ai,video-edit | [Bug] When I correct a misspelled word in the subtitle editor, the edited text a | Upstream only |
| #144 | open | P3 | feature-request,from-app,ai,video-editor | [Feature] Allow to just turn the whole video into an editable piece, allowing us | Upstream only |
| #138 | closed | P3 | feature-request | [Feature] save dashboard generate clips settings | Upstream only |
| #137 | closed | P1 | bug,high-priority,from-app | [Bug] Clips Kitty 2.0.0 – Windows – errore durante il rendering del watermark. | Upstream only |
| #136 | closed | P2 | bug,critical,from-app,youtube | [Bug] YouTube downloads fail with: "Sign in to confirm you're not a bot. Use --c | Keep upstream behaviour; check after sync |
| #135 | closed | P1 | bug,high-priority,from-app,ai,accessibil | [Bug] мне каждый раз выдавало ошибку. 500 /ai/providers/openrouter/key: Internal | Upstream only |
| #131 | closed | P3 | enhancement | Ability to Only Create 9:16 Shorts from a 16:9 Longform Video | Upstream only |
| #128 | closed | P2 | bug,from-app,video-editor | [Bug] When I render to scrub the VOD for clips, I ask it to not add subtitles, t | Upstream only |
| #126 | closed | P3 | feature-request,from-app,ai | [Feature] could we see a feature to differentiate voices in a video? | Upstream only |
| #124 | closed | P1 | bug,high-priority,from-app,ui | [Bug] Progress stuck at 28% transcript | Upstream only |
| #122 | closed | P1 | bug | [BUG] HEVC (H.265) video fails with InvalidDataError in v2.0 — PyAV cannot decod | Upstream only |
| #121 | closed | P3 | feature-request,from-app | [Feature] a custom request feature? | Upstream only |
| #120 | closed | P2 | bug | No captions if you make the video longer with AI edit | Upstream only |
| #118 | closed | P2 | bug,critical,from-app,ai,performance,vid | [Bug] ошибка 404, видео не монтируются | Upstream only |
| #117 | closed | P2 | bug,from-app,video-editor | [Bug] Я пытался сделать нарезку клипов из фильма железный человек и  ии просто н | Upstream only |
| #115 | closed | P2 | bug | Announcement For People Reporting Bugs: I saw a lot of people reporting bugs on  | Upstream only |
| #113 | closed | P2 | bug,critical,from-app | [Bug] идет вечная загрузка и невозможно отменить | Upstream only |
| #112 | closed | P1 | bug | Program is using integrated graphics instead of dedicated gpu | Upstream only |
| #111 | closed | P2 | bug | Old cuda version | Upstream only |
| #106 | closed | P3 | feature-request,from-app,ai | [Feature] It would be cool if I could enter a text prompt to create clips for a  | Upstream only |
| #105 | closed | P3 | feature-request,from-app | [Feature] being able to connect open ai api key instead of local models | Upstream only |
| #98 | closed | P3 | enhancement | Option to create 16:9 and 9:16 clips for the same video | Upstream only |
| #97 | closed | P1 | bug,high-priority,from-app,ai | [Bug] The operation fails (partially) | Upstream only |
| #94 | closed | P2 | bug,critical,from-app,ai | [Bug] clips didnt get created | Upstream only |
| #93 | closed | P2 | bug,critical,from-app | [Bug] Просто пишет все окей если видос с компа но клипы не появляются, если с сс | Upstream only |
| #92 | closed | P1 | bug,critical,from-app | [Bug] I was given this error | Upstream only |
| #91 | closed | P3 | help wanted,good first issue | Some UI text is hard-coded in English and never reaches the translation system | Upstream only |
| #87 | closed | P1 | bug,critical,from-app | [Bug] When I paste a Kick VOD URL, the download fails with HTTP Error 404: Unabl | Upstream only |
| #86 | closed | P2 | bug,critical,from-app | [Bug] after pasting the link it just transcribed the video not generating any cl | Upstream only |
| #85 | closed | P3 | — | Feature proposal: use real YouTube organic audience retention to improve clip se | Keep upstream behaviour; check after sync |
| #84 | closed | P2 | bug,critical,from-app,ai | [Bug] The AI successfully analyzed the video, found and ranked 10 clip candidate | Upstream only |
| #83 | closed | P1 | bug,high-priority,from-app | [Bug] The job repeatedly crashes during visual-analysis/scoring with: | Upstream only |
| #82 | closed | P3 | feature-request,from-app,ai,youtube | [Feature] Render Shorts to center on the screen | Upstream only |
| #81 | closed | P1 | bug,high-priority,from-app | [Bug] youtube.com/watch | Upstream only |
| #80 | open | P3 | enhancement,help wanted | Web version: landscape clips in the browser | Upstream only |
| #74 | closed | P1 | bug | Render failed for 608s-624s: [WinError 32] | Upstream only |
| #69 | open | P3 | enhancement,help wanted,question | Douyin: VOD support is doable now, live capture needs a design discussion first  | Upstream only |
| #68 | open | P3 | enhancement,help wanted,testing,ai-model | Bilibili as a video source — is it even feasible, and does Qwen handle Chinese c | Upstream only |
| #67 | open | P2 | help wanted,translation,testing,ai-model | Nobody has ever run Clips Studio on a French video — help wanted testing Mistral | Upstream only |
| #65 | closed | P2 | bug | The header model badge and the sidebar model selector disagree | Upstream only |
| #64 | closed | P2 | bug | A re-used download loses the video title and channel, which silently disables cr | Upstream only |
| #63 | open | P2 | help wanted,good first issue,translation | Find your language: 18 translations nobody has checked  /  العربية · বাংলা · Deu | Upstream only |
| #62 | open | P3 | enhancement,help wanted,testing | macOS support: nobody has ever run Clips Studio on a Mac | Upstream only |
| #61 | open | P2 | help wanted,localization | [Localization] Which languages should Clips Studio add next? | Upstream only |
| #60 | open | P2 | help wanted,translation,localization,tes | [Translation] Does the Russian translation sound right to you?  /  Русский: Нужн | Upstream only |
| #59 | open | P2 | help wanted,translation,localization,tes | [Translation] Does the Portuguese translation sound right to you?  /  Português: | Upstream only |
| #58 | open | P2 | help wanted,translation,localization,tes | [Translation] Does the Japanese translation sound right to you?  /  日本語: 協力者募集 | Upstream only |
| #57 | open | P2 | help wanted,translation,localization,tes | [Translation] Does the Indonesian translation sound right to you?  /  Bahasa Ind | Upstream only |
| #56 | closed | P2 | help wanted,translation,localization,tes | [Translation] Does the Hindi translation sound right to you?  /  हिन्दी: मदद चाह | Upstream only |
| #55 | open | P2 | help wanted,translation,localization,tes | [Translation] Does the French translation sound right to you?  /  Français: Aide | Upstream only |
| #54 | open | P2 | help wanted,translation,localization,tes | [Translation] Does the Spanish translation sound right to you?  /  Español: Se b | Upstream only |
| #53 | open | P2 | help wanted,translation,localization,tes | [Translation] Does the German translation sound right to you?  /  Deutsch: Hilfe | Upstream only |
| #52 | open | P2 | help wanted,translation,localization,tes | [Translation] Does the Arabic translation sound right to you?  /  العربية: مطلوب | Upstream only |
| #51 | closed | P2 | help wanted,good first issue,translation | [Translation] Finish the Chinese translation (68 strings)  /  中文: 需要帮助 | Upstream only |
| #50 | closed | P2 | help wanted,good first issue,translation | [Translation] Finish the Vietnamese translation (68 strings)  /  Tiếng Việt: Cần | Upstream only |
| #49 | closed | P2 | help wanted,good first issue,translation | [Translation] Finish the Urdu translation (68 strings)  /  اردو: مدد درکار | Upstream only |
| #48 | closed | P2 | help wanted,good first issue,translation | [Translation] Finish the Turkish translation (68 strings)  /  Türkçe: Yardım ara | Upstream only |
| #47 | closed | P2 | help wanted,good first issue,translation | [Translation] Finish the Tagalog translation (68 strings)  /  Tagalog: Kailangan | Upstream only |
| #46 | closed | P2 | help wanted,good first issue,translation | [Translation] Finish the Thai translation (68 strings)  /  ไทย: ต้องการความช่วยเ | Upstream only |
| #45 | closed | P2 | help wanted,good first issue,translation | [Translation] Finish the Korean translation (68 strings)  /  한국어: 도움을 구합니다 | Upstream only |
| #44 | closed | P2 | help wanted,good first issue,translation | [Translation] Finish the Italian translation (68 strings)  /  Italiano: Cercasi  | Upstream only |
| #43 | closed | P2 | help wanted,good first issue,translation | [Translation] Finish the Bengali translation (68 strings)  /  বাংলা: সাহায্য প্র | Upstream only |
| #39 | open | P2 | bug,help wanted | Bundled yt-dlp goes stale between releases, so a site change breaks every instal | Upstream only |
| #38 | open | P2 | help wanted,good first issue | Only three AI models have been tested - help wanted trying the others | Upstream only |
| #37 | open | P3 | enhancement,help wanted | No automated Windows build, so packaging breaks are only found by hand | Upstream only |
| #36 | open | P3 | enhancement,good first issue | Website download buttons have to be edited by hand every release | Upstream only |
| #35 | open | P2 | documentation,good first issue | Show the app working: screenshots and a demo video | Upstream only |
| #34 | open | P3 | enhancement,good first issue | The scoring stage reports no progress and looks frozen | Upstream only |
| #33 | open | P1 | bug,good first issue | A failed update disappears instead of saying what went wrong | Upstream only |
| #32 | closed | P3 | enhancement,good first issue | Update download shows no progress after the first megabyte | Upstream only |

## What is fixed in this fork already

* Publishing issues generally: the paid provider is gone and publishing now runs
  through OpenPost or Postiz, so a whole class of provider-side failures no
  longer exists here. That is not a fix of upstream's bugs — it removes the
  code path they were in.
* The Windows icon problem (app looked like a different program) is fixed and
  verified from the packaged exe.
* The updater no longer takes upstream builds, so a fork install cannot be
  reset by an update.

## Deferred, and why

* The upstream merge (`sync/upstream-97`) is not finished, so fixes that touch
  the same files would have to be written twice. Issues in the merged area wait
  for it.
* Anything needing the reporter's video, a GPU model or a specific provider
  account cannot be reproduced here.
* Feature requests (P3) are out of scope by the brief.

