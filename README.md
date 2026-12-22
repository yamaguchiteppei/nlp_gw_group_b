# Slide Library（仮称）

PDF・PPTXをスライド単位で探し、過去資料の構成や表現を再利用するためのプラットフォーム。研究室での利用から始めるが、用途は研究発表に限定しない。

## 目的

人間が資料をファイル単位だけでなく**ページ単位で検索・閲覧**できるようにする。また、AIエージェントが同じスライド資産を検索し、過去資料を参考に実用的なスライドを作成するための検索基盤を構築する。まず人間向けのライブラリを実装し、エージェントによる検索と生成への連携を段階的に進める。

## 背景

過去のPPTXや、PPTXから変換してGoogle Driveに保管したPDFは、通常ファイル単位で管理されている。「研究背景を説明するページ」「モデル概要図」のようなページ単位の発見が難しい。Google Driveの「論文読み会」「言語処理学会」などのフォルダ階層も、検索・絞り込みに利用したい。

## 最初の目標

React/Vite・TypeScriptのフロントエンドとPythonのバックエンドで、**PDF・PPTXの登録、ページ単位の一覧・詳細表示と簡単な検索**を作る。画面はAPIを呼び、資料タイトル・著者名・ページの見出し・概要を文字列検索し、著者・タグ・元フォルダで絞り込めるようにする。

Google Driveの指定フォルダ配下のPDF・PPTXを一括で取り込める。起動時と定期的に新規資料を自動取得する。更新・削除の同期は後続段階で扱う。

## ローカルでの起動

Docker Composeでフロントエンドとバックエンドを起動する。

```bash
docker compose up --build
```

画面は `http://localhost:3000`、APIの接続確認は `http://localhost:3000/api/health`、API仕様の確認は `http://localhost:3000/api/docs` で行う。停止する場合は `docker compose down` を実行する。ホスト側に公開する開発用ポートは `127.0.0.1:3000` のみとする。現在はPDF/PPTXの登録、ページ画像の生成、一覧・検索・詳細表示、元資料のダウンロードに対応している。

バックエンドのPython依存関係は `backend/pyproject.toml` と `backend/uv.lock` で管理し、コンテナのビルド時に `uv sync --locked` でインストールする。

フロントエンドをホストで `npm run dev` から起動する場合は、先にDocker Composeを起動する。`http://localhost:5173` の `/api` は `http://127.0.0.1:3000` を経由して同じバックエンドに接続する。Compose内のWebコンテナは直接APIサービスに接続する。

バックエンドのチェックは `docker compose exec api uv run --group dev ruff check .` と `docker compose exec api uv run --group dev pytest -q` で実行できる。フロントエンドは `frontend/` で `npm run lint` と `npm run build` を実行する。

PDF/PPTXは画面の「Google Driveから一括取り込み」または「手元のファイルから選択」で登録できる。検証用ファイルを `data/imports/` に配置することもできるが、置くだけでは自動登録されない。`data/` はGitの管理対象外で、バックエンドには `/data` としてマウントされる。初期運用では研究室メンバーが資料の閲覧・登録・編集を共通で行う。実資料を扱う前に、配信先の到達範囲とブラウザからの更新リクエストの保護を[Issue #30](https://github.com/yamaguchiteppei/nlp_gw_group_b/issues/30)で確認する。

## 研究室のGoogle Drive接続

1. Google Drive APIを有効化し、サービスアカウントを作成する。対象フォルダをサービスアカウントのメールアドレスへ「閲覧者」として共有する。
2. 取得した認証JSONをプロジェクト直下の `secrets/credentials.json` に保存する。`secrets/.gitkeep` だけを追跡し、認証JSONはGit管理対象外にする。認証JSONはAPIコンテナだけに `/run/secrets/credentials.json` として読み取り専用でマウントする。認証JSONはフロントエンドやDockerイメージに含めない。
3. `.env.example` を `.env` にコピーする。対象フォルダIDの既定値は `1IZu3zbyd9QbgOW8YfG6Vz1HCRa5p1jzL`。変更する場合は `GOOGLE_DRIVE_FOLDER_ID` を設定する。OAuthクライアントID・クライアントシークレット・リフレッシュトークンは不要。
4. `docker compose up --build -d` を実行する。API起動時に指定フォルダと全サブフォルダを探索し、PDF・PPTXを自動取得する。以後はジョブ終了から既定300秒ごとに新規ファイルを確認する。登録済みのDriveファイルIDはスキップする。
5. [登録画面](http://localhost:3000/register)で自動取り込みの進捗を確認できる。対象フォルダを手動で選んで一括取り込みする操作も引き続き利用できる。

| 設定 | 既定値・用途 |
| --- | --- |
| `GOOGLE_DRIVE_FOLDER_ID` | 上記の研究室フォルダID |
| `GOOGLE_DRIVE_AUTO_IMPORT` | Composeでは `true`。`false` で自動取り込みを停止 |
| `GOOGLE_DRIVE_IMPORT_INTERVAL_SECONDS` | `300`。最短60秒。不正な値は300秒 |
| `GOOGLE_APPLICATION_CREDENTIALS` | Composeが `/run/secrets/credentials.json` に固定。Docker外で実行する場合は認証JSONのローカル絶対パスを設定 |

自動取り込みはAPIが起動している間だけ動作する。Docker外で実行する場合は `GOOGLE_DRIVE_AUTO_IMPORT=true` を明示する。認証エラーがあってもAPIは起動を継続し、次の間隔で再試行する。設定・権限を直した後は `docker compose up -d` で環境変数を反映できる。Google公式の[サービスアカウント認証](https://googleapis.dev/python/google-auth/latest/reference/google.oauth2.service_account.html)を利用する。

認証情報はバックエンドのみで使用し、ブラウザへ返さない。共有ドライブにも対応する。対象フォルダ自身と配下だけを参照し、ショートカットやGoogleスライド形式は対象外とする。PDF・PPTX本体をサーバーへコピーするため、端末への事前ダウンロードは不要。フォルダ階層は指定したルートフォルダ名を含めて自動保存する。容量上限は各200 MiB。Driveの所有者を資料の作成者として自動登録しない。

取り込みはサーバー側のジョブとして順番に実行し、画面に対象・成功・スキップ・失敗件数と失敗理由を表示する。画面を閉じても続行し、ブラウザを開き直すと前回のジョブを再表示する（ブラウザの保存機能が使える場合）。API再起動後も未完了ジョブを再開する。タイトルにはファイル名（拡張子を除く）を使い、作成者は空のままとする。登録済みのDriveファイルIDはスキップするため、同じフォルダを再実行しても重複登録しない。解析に失敗した資料は同じ資料IDで再試行する。失敗したファイルがあっても残りの処理は続ける。

同時に実行できる一括取り込みは1件。1ジョブの上限は資料1,000件・フォルダ1,000個・一覧10,000ページ・ダウンロード本体合計1 GiB（プレビュー画像は含まない）。対象の探索に失敗・上限超過した場合は登録を始めず、ジョブ全体を失敗として表示する。各ファイルの容量超過・権限不足・解析失敗はファイル単位で報告する。フォルダを分けて実行することで上限内に収められる。`/data/drive-imports.json` にジョブとファイルごとの進捗を保存する。

新規ファイルの定期取得に対応する。既に登録した資料の内容更新・削除は同期しない。取り込んだコピーにはDrive側のアクセス権が引き継がれず、このライブラリの利用者全員が閲覧できる。認証アカウントと対象フォルダは、研究室内で共有可能な範囲に設定する。

## 機能の展開

| 段階 | 到達点 |
| --- | --- |
| 1. Slide Library | PDF・PPTXを登録し、ページを表示・保存・絞り込みできる |
| 2. Drive連携 | 元のフォルダ階層を保ってPDF・PPTXを一括取り込みできる（実装済み）。新規資料の自動取得に対応。既存資料の更新・削除同期は今後 |
| 3. 検索拡張 | タグ候補・Embedding・画像特徴などを評価して追加する |
| 4. 生成連携 | 検索したスライドを参考に編集可能なPPTXを制作する |

デザイン比較機能は、必要に応じて追加する。

## 設計資料

- [基本設計](docs/architecture.md)：構成、段階的な実装範囲、セキュリティ方針
- [データ設計](docs/data-model.md)：資料・ページ・タグ・フォルダ階層
- [API仕様](docs/api.md)：検索、詳細、PDF/PPTX登録
- [開発への参加方法](docs/CONTRIBUTING.md)：Issue、PR、レビュー、CI
