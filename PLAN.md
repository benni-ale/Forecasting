# Piano — scorer locale stile Alpha Vantage
_Aggiornato: 2026-12-07_ · `[x]` fatto · `[ ]` da fare · ❓ da decidere · codice in `ml/` (escluso da git)

## 1. Preparazione ✅
- [x] Archivio: 1,02 M articoli AV unici · Ollama + qwen2.5:1.5b · formato compatto ↔ JSON AV

## 2. Modello
- [x] Baseline 1.5B 4-shot (vecchio formato/test): MAE 0,289 · etichetta 41 % · ticker/topics F1 ~65 % · ~1 s/articolo
- [ ] Rifare baseline sul nuovo test (con candidati)
- [ ] ❓ Test Qwen 2.5 3B → scegliere 1.5B o 3B

## 3. Dataset
- [x] Anagrafica: 10.057 `companies` da `/api/companies` · 6.188 senza nome → completati da liste ufficiali Nasdaq Trader · copre 98,5 % delle menzioni AV
- [x] Rilevatore candidati `ml/candidates.py`: regex ticker + nomi/alias + parole comuni dai dati · recall 67 % · precisione 70 % · 1,4 candidati/articolo
  - tetto ~71 %: il 24,5 % dei ticker AV non è nominato nel testo (aziende "collegate") → li può aggiungere solo il modello
- [x] Prompt con `Candidates: KFRC=Kforce; …` (il modello sceglie, non ricorda)
- [x] Aziende mai viste: 1.344 ticker (10 %, esclusi i 200 più frequenti) tolti dal train · 176 articoli di test li citano
- [x] Export v2: 60k train · 2k val · 2k test · opzioni `--per-label`, `--gzip`, `--no-candidates`
- [ ] Verificare export riproducibile (fix applicato, verifica interrotta)
- [ ] Export finale: 250k train (`--per-label 50000 --gzip`)

## 4. RunPod
- [ ] `train.py`: leggere `train.jsonl.gz`
- [ ] Pod RTX 4090 · upload · smoke test 5k · training · GGUF
- [ ] Scaricare GGUF + `lora/` · cancellare pod · backup `ml/`

## 5. Valutazione
- [ ] `evaluate.py`: metriche separate aziende viste / mai viste (identificazione vs sentiment)
- [ ] `ollama create` · battere MAE 0,197 / etichetta 42 % / F1 65 % · test su testi RSS

## 6. Produzione
- [ ] `score_articles.py`: `articles_unscored` → rilevatore (+ ticker del feed) → Ollama → `articles` · run notturno Windows
- [ ] Aggiornare `companies.json` / liste Nasdaq periodicamente (le aziende nuove entrano nei candidati senza riaddestrare)

## 7. Nuove companies ❓ (logica mancante per replicare AV)
- [ ] Problema: `companies` cresceva solo dai ticker nel `ticker_sentiment` AV (`/api/companies/get-tickers-from-articles` + fetch AV OVERVIEW / FMP) → con AV fermo nessun ticker nuovo (IPO, società mai citate)
- [ ] Scoperta: ticker emessi dallo scorer in `articles` + `candidate_ticker:*` in `articles_unscored` (Stock Titan, Seeking Alpha, "(NASDAQ: X)") assenti da `companies`
  - a. regex ticker nel testo `(NASDAQ: X)`, `$X` · b. ticker dai metadati del feed · c. NER (spaCy) → nome → ticker via lista SEC `company_tickers.json` / FMP search · d. ticker proposti dallo scorer (da verificare sempre)
- [ ] Coda candidati: tabella `ticker_candidates` (ticker, nome, first_seen, n_menzioni, fonte, stato) → verifica esistenza (SEC/FMP) → `companies` · coordinare con chat raccolta news
- [ ] Anagrafica: job schedulato che scarica i ticker nuovi (AV free / FMP) e li inserisce in `companies` · ❓ colonna `data_source`
- [ ] Effetto: `english_news_collector.py` li copre da solo (rilegge `companies` a ogni giro → `rss_ticker_schedule`)
