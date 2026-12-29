# 人名の表記を HIMIKO の定義にそろえる手順書（`epig:personName` の廃止）

2026-12-29 作成。inscription_llm で開いた Claude Code が実行する想定で書いた。
**【ユーザー】** の作業は Claude にはできない。本番 Fuseki を変える手順（手順 7）は、始める前にユーザーの了解を取る。

## 進み具合（2026-12-29）

手順 1〜9 は実施済み（手順 9 は doctoral_thesis 側で実施）。残りは、SHACL への `epig:personName` の検査の追加（任意）と、`refactor/surface-form` ブランチ（inscription_llm、ai_epigraphy_editor。コミット済み）の取り込み。

- 本番は全件の入れ替えではなく、SPARQL Update 1 回で直した（24 秒、204）。更新文・戻し用・更新前の値は `pipeline/provenance/prod_rollback_20261229/`（git 管理外）。手順 6 の書き出しは照合だけに使い、`rdf_output_himiko/` は更新していない。
- 本番の件数: 総数 6,220,353 → 6,188,513。`epig:personName` 77,081 → 0、人物言及の `hmki:surfaceForm` 77,081、`rdfs:label` 0 → 45,241。値は新しいコードの書き出しと全件一致。
- roman_atlas は `0f810fa` で公開済み。
- 戻すときは、下の「戻し方」の全件入れ直しではなく `rollback.ru` を使う（手元の Jena 5.1.0 で元に戻ることを確認済み）。
- 手順 3 の正規表現は、先に出てくる `hmki:surfaceForm` に当たるので、両方を順に試す形にした。
- 影響一覧にない利用箇所: `atag/autolink/scripts/autolink.py`（と試作の `feasibility_autolink.py`）。対応済み。`rdfs:label` を手がかりに加え、英語除外を人物の `hmki:surfaceForm` にはかけないようにした。全 50,873 碑文で、移行前と同じ 132,714 件の紐付けになる（直さないと 6,227 件が失われた）。旧版は `atag/autolink/migration/*.before_20261229`。

## 背景

HIMIKO は `hmki:surfaceForm` を「史料上の表記（綴り字そのまま）。異形・略記なども含めて記録する」と定義している（`hmk_ontology/ontology/hmk_owl/himiko_intrinsic.ttl`）。
しかし現在の `create_rdf_himiko.py` は、人物言及に対して次のように出力している。

| JSON のフィールド | 中身（例：EDCS-04001256） | 現在の出力先 |
|---|---|---|
| `person_name` | `Iulia L(uci) f(ilia) Sev[era]`（碑文上の表記） | `epig:personName` |
| `person_name_readable` | `Iulia Severa, daughter of Lucius`（読みやすい形・説明） | `hmki:surfaceForm` |
| `person_name_normalized` | `Septimius Severus`（皇帝のみ。一覧からの完全一致） | `hmki:normalizedForm` |

つまり `hmki:surfaceForm` に定義と異なる値（読みやすい形）が入り、本来 `hmki:surfaceForm` に入るべき碑文上の表記が epig 独自の `epig:personName` に入っている。
`epig:personName` は HIMIKO の語彙と重複しているため、`epig:normalizedName` を廃止したとき（2026-10-15、`RDF_DESIGN.txt` 9 節）と同じ方針で廃止する。

## 決まっていること（変換規則）

人物言及（`epig:PersonReference`）について、JSON から RDF への対応だけを変える。**JSON（`validated_career_graphs/` など）は書き換えない。LLM による再抽出もしない。**

| JSON のフィールド | 変更前 | 変更後 |
|---|---|---|
| `person_name` | `epig:personName` | **`hmki:surfaceForm`** |
| `person_name_readable` | `hmki:surfaceForm` | **`rdfs:label`**（`person_name` と同じ値なら出さない） |
| `person_name_normalized` | `hmki:normalizedForm` | 変えない |

- `person_name` が空のときだけ、`person_name_readable` を `hmki:surfaceForm` に使う（SHACL の「surfaceForm をちょうど一つ」を満たすため）。
- 共同体言及（`community_name` → `hmki:surfaceForm`）は、プロンプトで「碑文に現れる形（ラテン語形）」と指示しており、すでに定義どおりなので変えない。
- `epig:personName` は hmk_ontology で `owl:deprecated true` にする（削除はしない。旧い出力や外部のクエリが参照するため）。

### `person_name_readable` を `hmki:normalizedForm` にしない理由

`person_name_readable` には「daughter of Lucius」のような説明が含まれることがあり、「略語展開後、標準綴りに戻したもの」という `hmki:normalizedForm` の定義に合わない。
また `hmki:normalizedForm` は皇帝の同定（`add_wikidata_links.py` と `link_entity_in_context.py`）の手がかりとして使われているので、中身を変えると同定が壊れる。表示用の名前なので `rdfs:label` にする。

## 影響を受けるファイル

| リポジトリ | ファイル | 内容 |
|---|---|---|
| hmk_ontology | `ontology/epig_ontology.ttl` | `epig:personName` を非推奨にする |
| hmk_ontology | `ontology/shapes/epig_shapes.ttl` | （任意）`epig:personName` を持たないことを検査する |
| inscription_llm | `pipeline/provenance/create_rdf_himiko.py` | 人物言及の出力（700〜725 行付近）と `HISTORY_FIELD_PREDICATE`（1299〜1300 行） |
| inscription_llm | `pipeline/provenance/add_wikidata_links.py` | 143 行の `hmki:surfaceForm` による代替照合を `rdfs:label` にする |
| inscription_llm | `pipeline/validation/grounding/find_ungrounded_persons.py` | 62 行のクエリの `epig:personName` を `hmki:surfaceForm` にする |
| inscription_llm | `pipeline/provenance/prototype_layered_entityref.py` | 試作。直すか、冒頭に「旧方式」と注記する |
| inscription_llm | `pipeline/prompt_template.py` | 108 行付近。`person_name` / `person_name_readable` の説明を明確にする（出力形式は変えない） |
| inscription_llm | `pipeline/provenance/docs/RDF_DESIGN.txt` | 9 節に `epig:personName` の廃止を追記する |
| inscription_llm | `docs/figures/plot_kg_schema.py`（55 行）、`docs/data_model.html` | 図と説明の `personName` を直す |
| ai_epigraphy_editor | `src/editor.js` | 782 行の `historyBtn(..., 'personName')` を `'surfaceForm'` にする（`historyBtn` は現在空の関数なので見た目は変わらない） |
| roman_atlas | `app/utils/sparql.ts` | 814〜815 行（説明）、928〜929 行、1133 行。下の手順 5 を参照 |

## 守ること

- **始める前に、URI 切り替え（`docs/URI_MIGRATION_RUNBOOK.md`）が本番まで終わっていることを確かめる。** 終わっていなければ、この作業はその後に回す。両方を同時に進めると件数の照合ができなくなる。
- 各リポジトリには未コミットの変更がある。作業ブランチを切り、コミットの範囲はユーザーに確認してから決める。
- 本番の認証情報は `~/.netrc`（`curl -n`）を使う。パスワードを読まない、表示しない、ファイルに書かない。

---

## 手順 0. 事前確認

    cd /Users/junogawa/Dropbox/PC/Projects/inscription_llm
    git status --short | head
    git log --oneline -3

本番の現在の件数を控える（読み取りだけ）。`<SPARQL>` は本番の SPARQL エンドポイント（メモリ `reference_fuseki_upload.md` を参照）。

    curl -s -H 'Accept: text/csv' <SPARQL> --data-urlencode 'query=
      PREFIX epig: <https://epigratlas.com/ontology#>
      PREFIX hmki: <urn:himiko:ontology:intrinsic:>
      SELECT (COUNT(*) AS ?personName) (SUM(?sf) AS ?surfaceForm) WHERE {
        GRAPH ?g { ?p a epig:PersonReference ; epig:personName ?n .
                   OPTIONAL { ?p hmki:surfaceForm ?s } BIND(IF(BOUND(?s),1,0) AS ?sf) } }'

`personName` と `surfaceForm` の数を控えておく（手順 8 で比べる）。

## 手順 1. hmk_ontology を直す

**2026-12-29 に実施済み（未コミット）。** `epig_ontology.ttl` で `epig:personName`・`epig:edcsId`・`epig:inscriptionText` を `owl:deprecated true` にし、置き換え先を `rdfs:comment` に書いた。`epig.html`、`figs/epig_tables.html`、`figs/epig_schema_style_tables.{html,tex}`、`webvowl/data/epig.json` も再生成した（非推奨の語彙は生成物から外れる）。SHACL（`shapes/epig_shapes.ttl`）は、データの移行が済むまで変えていない。以下は記録として残す。


`ontology/epig_ontology.ttl` の `epig:personName`（1396 行付近）を次のようにする。

```turtle
epig:personName a owl:DatatypeProperty ;
    rdfs:label "person name"@en , "人名"@ja ;
    rdfs:comment """人物言及の碑文上の表記 (旧スタイル RDF)。hmki:surfaceForm を使用すること。
碑文上の表記が epig:personName に、読みやすい形が hmki:surfaceForm に入っており、
hmki:surfaceForm の定義（史料上の表記）と食い違っていたため統合した。
読みやすい形は rdfs:label で表す。"""@ja ;
    rdfs:domain epig:PersonReference ; rdfs:range xsd:string ;
    owl:deprecated true .
```

（任意）`ontology/shapes/epig_shapes.ttl` の PersonReference の形に、`epig:personName` を持たないことの検査を加える。

```turtle
    sh:property [ sh:path epig:personName ; sh:maxCount 0 ; sh:severity sh:Warning ;
        sh:message "epig:personName は廃止。hmki:surfaceForm を使う" ] ;
```

ドキュメントを生成し直す（`ontology/README.md` の手順に従う。`build_epig_docs.py`、`build_epig_tables.py` など）。

## 手順 2. create_rdf_himiko.py を直す

人物言及の出力（700〜725 行付近）:

```python
        p_name   = person.get('person_name', '')
        readable = person.get('person_name_readable', '')
        ...
        # hmki:surfaceForm = 碑文上の表記（HIMIKO の定義）。空のときだけ読みやすい形で代える
        surface = p_name or readable
        lines.append(f'  {p_uri}')
        lines.append(f'    a epig:PersonReference ;')
        if surface:
            lines.append(f'    hmki:surfaceForm {_lit(surface)} ;')
        # 読みやすい形は表示用のラベル
        if readable and readable != surface:
            lines.append(f'    rdfs:label {_lit(readable)} ;')
        # epig:personName は出力しない（2026-12 廃止）
```

`HISTORY_FIELD_PREDICATE`（1299〜1300 行）:

```python
    'persons[].person_name':                       'hmki:surfaceForm',
    'persons[].person_name_readable':              'rdfs:label',
```

`'Parse Error'` などの判定（703、910、1151 行）は `person_name` を見ているので変えない。

## 手順 3. 関連スクリプトを直す

- `add_wikidata_links.py` 143 行: 代替照合を `rdfs:label` で行う。
  `m = re.search(r'(?:rdfs:label|hmki:surfaceForm)\s+"([^"]+)"', block_text)`
  （旧い TriG にも効くよう `hmki:surfaceForm` も残す。`epig:normalizedName` の扱いと同じ考え方）
- `find_ungrounded_persons.py` 62 行: `OPTIONAL { ?p hmki:surfaceForm ?name }`。PREFIX に `hmki:` があるか確かめる。
- `prompt_template.py` 108 行付近の説明を明確にする（キー名と出力形式は変えない）:
  - `person_name`: 「碑文に現れるとおりの表記。省略の展開や欠損の補いの記号（( ) [ ]）も含めて写す」
  - `person_name_readable`: 「表示用の読みやすい形」
- `prototype_layered_entityref.py`: 本番では使っていなければ、冒頭に「旧方式（epig:personName を使う）」と注記するだけでよい。
- `RDF_DESIGN.txt` 9 節に 1 行加え、廃止の理由を `epig:normalizedName` の段落にならって書く。
- `docs/figures/plot_kg_schema.py` と `docs/data_model.html` の `personName` を直す。

## 手順 4. テストと 1 地域の書き出し

テストを加える（`tests/test_rdf_versions.py` か新しいファイル）:

- 人物言及の `hmki:surfaceForm` が JSON の `person_name` と一致する
- `epig:personName` が出力されない
- `person_name_readable` が `person_name` と違うときだけ `rdfs:label` が出る
- `person_name` が空のとき、`hmki:surfaceForm` が `person_name_readable` になる

実行する:

    cd /Users/junogawa/Dropbox/PC/Projects/inscription_llm/pipeline/provenance
    for t in change_log link_entity_in_context rdf_versions shacl_shapes; do python3 -m unittest tests/test_$t.py; done
    OUT="$(mktemp -d)"; python3 create_rdf_himiko.py --places Remada_Tillibari --output-dir "$OUT"
    grep -rc 'epig:personName' "$OUT" | grep -v ':0$'      # 何も出なければよい
    grep -rho 'hmki:surfaceForm "[^"]*"' "$OUT" | head      # 碑文上の表記（( ) [ ] を含む）になっている

テストが `test_shacl_shapes.py` の SHACL 検査で通ることも確かめる。

## 手順 5. アプリを直す

**roman_atlas `app/utils/sparql.ts`:** 現在は `epig:personName` を `person_name`、`intr:surfaceForm` を `person_label`（表示名）として読んでいる。表示名が碑文上の表記に変わってしまわないよう、次のようにする。

- 928〜929 行: `?person_name` は `intr:surfaceForm` から、`?person_label` は `rdfs:label` から取り、なければ `intr:surfaceForm` を使う（`COALESCE`）。
- 1133 行: `?oLabel` を `rdfs:label`、なければ `intr:surfaceForm` から取る。
- 814〜815 行と 1071 行の説明を直す。
- 旧データ（`epig:personName` を持つもの）が残っている間も動くよう、`OPTIONAL { ?person epig:personName ?old }` を代替として残すかどうかは、手順 7 の順序で決める（先にデータを入れ替えるなら不要）。

**ai_epigraphy_editor `src/editor.js` 782 行:** `'personName'` を `'surfaceForm'` にする。

## 手順 6. 全件を書き出す

いつもの手順で全地域を書き出す（`pipeline/WORKFLOW.md` の該当節とメモリ `reference_fuseki_upload.md` を参照）。書き出したら数を確かめる。

    grep -c 'epig:personName' <出力した all.trig>         # 0
    grep -c 'a epig:PersonReference' <出力した all.trig>   # 手順 0 の personName の数と同程度
    grep -c 'hmki:surfaceForm' <出力した all.trig>

## 手順 7. 本番に入れる 【ユーザーの了解が必要】

**始める前にユーザーの了解を取る。** 投入は、これまでと同じ方法で行う（メモリ `reference_fuseki_upload.md`）。認証は `~/.netrc` を使い、パスワードをコマンドに書かない。
roman_atlas は、データを入れ替えた直後に手順 5 の変更をデプロイする（入れ替え前にデプロイすると、表示名が一時的に碑文上の表記になる）。

## 手順 8. 本番で確認する

    curl -s -H 'Accept: text/csv' <SPARQL> --data-urlencode 'query=
      PREFIX epig: <https://epigratlas.com/ontology#>
      PREFIX hmki: <urn:himiko:ontology:intrinsic:>
      PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
      SELECT (COUNT(DISTINCT ?p) AS ?persons) (COUNT(?old) AS ?personName) (COUNT(?l) AS ?labels) WHERE {
        GRAPH ?g { ?p a epig:PersonReference .
                   OPTIONAL { ?p epig:personName ?old } OPTIONAL { ?p rdfs:label ?l } } }'

`personName` が 0、`persons` が手順 0 の数と同程度ならよい。roman_atlas で人物の表示名と、碑文の人物一覧を目で確かめる。

## 手順 9. 博士論文を直す

`doctoral_thesis` 側で、変換後の実データに合わせて次を直す（doctoral_thesis で開いた Claude Code に依頼する）。

- `chapters/chapter4.tex` の Turtle の例（EDCS-04001256 の人物言及 601〜611 行付近、909 行、1186 行、1475 行付近）を、本番から取り直した値にする。
- 同じく epig のプロパティ表から `epig:personName` の行を削り、「（65 件）」を「（64 件）」にする。
- `chapters/chapter3.tex` に、`hmki:surfaceForm`（史料上の表記）と `hmki:normalizedForm`（正規化表記）の定義を一文で補う。

## 戻し方

- コード: 各リポジトリの作業ブランチのコミットを `git revert` する。
- 本番: 手順 7 の前の全件書き出し（前回の all.trig）を、いつもの手順で入れ直す。roman_atlas は手順 5 のコミットを revert してデプロイする。
- hmk_ontology: `owl:deprecated` を外すだけでよい（`epig:personName` の定義は残してある）。

---

## 付記: `epig:edcsId` と `epig:inscriptionText`（2026-12-29 に方針決定）

### `epig:edcsId` は残す（`hmkp:sourceId` の下位プロパティ）

EDCS の番号は碑文データの基本的な参照の拠点なので、識別子の体系を明示する専用のプロパティとして残す（ユーザーが決定）。
hmk_ontology では次のようにした（未コミット）。

- `epig:edcsId` の `owl:deprecated` を外し、`rdfs:subPropertyOf hmkp:sourceId` とした。
- `hmkp:sourceId` の定義域を `hmkp:Text` から `hmkp:Source ∪ hmkp:Text` に広げた（`hmkp:origPlace` と同じ）。
  広げないと、RDFS の推論で `epig:edcsId` を持つ碑文（`epig:Inscription`）が `hmkp:Text` と推論されてしまう。

データ・コード・SHACL は変えなくてよい。`create_rdf_himiko.py` は今までどおり碑文に `epig:edcsId` を出し、atag はテキストに `hmkp:sourceId` を出す。
SHACL の「碑文は edcsId をちょうど一つ持つ」もそのまま正しい。

### `epig:inscriptionText` は `hmkp:textContent` に統合する（出力をやめる）

**2026-12-29 に本番まで実施済み。**

- 本番: `epig:inscriptionText` 51,921 → 0。`himiko_epigraphy` の総数は 6,188,513 → 6,136,775、`atag_epigraphy` は 17,909,082 → 17,927,850。
- 消す前に、本番の `atag_epigraphy` に欠けていた 23 碑文のテキストを補った（12-15 に `add_missing_tei.py` で作ったが未投入だった）。`himiko_epigraphy` にも、その 23 版の `hmkp:isReadingOf` と `hmkp:mentions`（183 件）を足した。共同体の奉献者の関係 2 件（EDCS-06000398、EDCS-23100010）への言及は、関係そのものが本番に未投入なので入れていない。
- 原文が要る処理は `pipeline/original_texts.py` で JSON から読む: `find_ungrounded_persons.py`、`upsert_to_pinecone.py`、`build_office_benefaction.py`、inscription_mining の `office_benefaction/extract_office_benefaction.py`（下の一覧にない利用箇所）。
- 投入したファイルと戻し用は `pipeline/provenance/prod_rollback_20261229_text/`（git 管理外、README.md に説明）。
- SHACL は `epig:inscriptionText` を検査していないので、変更なし。

hmk_ontology では非推奨（`owl:deprecated`）のまま。本番の件数（2026-12-29）: `epig:inscriptionText` 51,921。

**中身が異なることに注意する。** 本番で確かめた例:

| | EDCS-04001256 |
|---|---|
| `epig:inscriptionText`（碑文） | `Di{i}s Man[ibus] / sacrum / Iulia L(uci) filia Sev[era] / ...`（EDCS の原文。校訂記号つき） |
| `hmkp:textContent`（atag、現在の版） | `Diis Manibus` ⏎ `sacrum` ⏎ `Iulia Luci filia Severa` ...（記号を外し、省略を展開した本文） |

原文の記号（省略・欠損・誤記の訂正）は、atag のアノテーション（`hmkp:hasAnnotation`、`hmktei:kind` など）と、版の `prov:wasDerivedFrom` が指す EDCS の記録（`https://edcs.hist.uzh.ch/inscription/<番号>`）に残る。

手順:

1. 利用側を書き換える。本文は `?ins hmkp:bears ?text . ?v hmkp:isReadingOf ?text ; hmkp:textContent ?c`（現在の版は `FILTER NOT EXISTS { ?v2 prov:wasRevisionOf ?v }`）で取る。atag の本文は別データセット（`atag_epigraphy`）にあるので、SERVICE で結合せず、別々に問い合わせて手元で突き合わせる（メモリ `reference_fuseki_upload.md` の 2026-12-06 の注意）。
   - `pipeline/validation/grounding/find_ungrounded_persons.py`（55 行）: 根拠の原文（校訂記号つき）との照合に使っている。記号を外した本文では照合の結果が変わるので、JSON の `original_data.inscription` を読むように直すのがよい。
   - `pipeline/upsert_to_pinecone.py`（93 行）: JSON を読んでいるなら変更不要か確かめる。
   - `network_analysis/chen_method/build_office_benefaction.py`（206 行）
2. `create_rdf_himiko.py`（553 行付近）で `epig:inscriptionText` の出力をやめる。
3. テスト、1 地域の書き出し、全件の書き出し、本番への投入（ユーザーの了解が必要）、件数の確認は、本書の手順 4〜8 と同じ。確認では `epig:inscriptionText` が 0 になること。
