"""Human descriptions of the Postgres tables, shown in the SQL Query GUI.

Kept in code (not COMMENT ON) so they are versioned and need no DB writes.
Update here when a table or column changes.
"""

TABLE_DOCS = {
    "articles": {
        "description": "Notizie con sentiment nel formato Alpha Vantage NEWS_SENTIMENT. Alimenta dashboard e KPI. "
                       "Gli articoli più vecchi di RETENTION_DAYS (180) vengono cancellati da prune_old_news; "
                       "ogni notte archive_job li copia su MotherDuck.",
        "columns": {
            "id": "Identificativo interno.",
            "url": "Link all'articolo: chiave naturale, usata per evitare duplicati.",
            "title": "Titolo.",
            "source": "Testata (MarketBeat, Yahoo Finance, Motley Fool…).",
            "time_published": "Data e ora di pubblicazione (UTC).",
            "summary": "Riassunto (AV: ~440 caratteri in media).",
            "overall_sentiment_score": "Sentiment complessivo da -1 a 1.",
            "overall_sentiment_label": "Etichetta del punteggio: Bearish ≤ -0.35 < Somewhat-Bearish ≤ -0.15 < Neutral < 0.15 ≤ "
                                       "Somewhat-Bullish < 0.35 ≤ Bullish.",
            "ticker_sentiment": "JSON: per ogni ticker citato {ticker, relevance_score 0–1, ticker_sentiment_score -1–1, "
                                "ticker_sentiment_label}. Base dei KPI per ticker.",
            "topics": "JSON: temi dell'articolo {topic, relevance_score} (earnings, technology…).",
            "banner_image": "URL dell'immagine di copertina.",
            "source_domain": "Dominio del link (es. www.fool.com).",
            "provider": "Pipeline che l'ha inserito: alpha_vantage, rss_italia, rss_en (scorer locale).",
            "created_at": "Quando è stato inserito nel database.",
            "updated_at": "Ultimo aggiornamento della riga.",
        },
    },
    "articles_unscored": {
        "description": "Sala d'attesa: notizie RSS raccolte da english_news_collector.py ma non ancora valutate. "
                       "Lo scorer locale le legge, calcola il sentiment e le sposta in articles.",
        "columns": {
            "id": "Identificativo interno.",
            "url": "Link all'articolo (senza parametri di tracking): chiave per evitare duplicati.",
            "title": "Titolo.",
            "source": "Testata. Per Yahoo è l'editore originale (Motley Fool, TheStreet…).",
            "time_published": "Data e ora di pubblicazione (UTC).",
            "summary": "Descrizione del feed, o le prime ~500 battute del testo se la descrizione era corta "
                       "(topic summary_from_page). Vuota per i feed con solo titolo non leggibili.",
            "overall_sentiment_score": "Sempre vuoto qui: lo calcola lo scorer.",
            "overall_sentiment_label": "Sempre vuoto qui.",
            "ticker_sentiment": "Sempre [] qui.",
            "topics": "Indizi: candidate_ticker:<T> (ticker trovati nel feed), rss_title_only (solo titolo), "
                      "summary_from_page (testo dalla pagina), page_unavailable (pagina non leggibile, non si riprova).",
            "banner_image": "URL dell'immagine, se il feed la fornisce.",
            "source_domain": "Dominio del link.",
            "provider": "rss_en.",
            "full_text": "Testo completo dell'articolo letto dalla pagina con trafilatura (max 20.000 caratteri). "
                         "Vuoto se la pagina non è leggibile (robots.txt, 403) o non è servita.",
            "created_at": "Quando è stato raccolto.",
        },
    },
    "rss_ticker_schedule": {
        "description": "Agenda del collector per i feed Yahoo per ticker: quando ricontrollare ogni ticker. "
                       "Intervallo = metà del tempo in cui il feed (~20 titoli) si riempie, tra 1 e 72 ore.",
        "columns": {
            "ticker": "Ticker (da companies).",
            "next_poll_at": "Quando interrogarlo di nuovo (UTC).",
            "last_polled_at": "Ultimo controllo (UTC), dal job orario o dal News Lab con 'Salva'.",
            "last_items": "Notizie presenti nel feed all'ultimo controllo.",
            "interval_hours": "Ore tra un controllo e il successivo.",
            "consecutive_errors": "Errori di fila (0 = ok). Con errori il ticker viene ritentato sempre più di rado.",
        },
    },
    "companies": {
        "description": "Anagrafica delle aziende (~10.000 ticker, quelli citati da Alpha Vantage). Dati da Alpha Vantage "
                       "OVERVIEW o Financial Modeling Prep; ~3.900 hanno descrizione e dati.",
        "columns": {
            "ticker": "Simbolo di borsa: chiave.",
            "name": "Nome dell'azienda.",
            "business_description": "Descrizione dell'attività.",
            "pipeline_description": "Descrizione di prodotti/pipeline (spesso vuota).",
            "sector": "Settore (TECHNOLOGY, HEALTHCARE…).",
            "industry": "Industria, più specifica del settore.",
            "exchange": "Borsa (NASDAQ, NYSE…). Vuota per i ticker mai arricchiti.",
            "market_cap": "Capitalizzazione in USD.",
            "website": "Sito web.",
            "ceo": "Amministratore delegato.",
            "employees": "Numero di dipendenti.",
            "address": "Indirizzo.",
            "city": "Città.",
            "state": "Stato/provincia.",
            "country": "Paese.",
            "phone": "Telefono.",
            "embedding_vector": "Vettore di embedding della descrizione (cache, opzionale).",
            "last_updated": "Ultimo aggiornamento dei dati.",
            "last_error_date": "Giorno dell'ultimo errore di scaricamento (evita di riprovare lo stesso giorno).",
            "last_error_message": "Ultimo messaggio di errore.",
            "created_at": "Quando è stata inserita.",
        },
    },
    "company_embeddings": {
        "description": "Embedding (vettori) delle descrizioni aziendali, per la similarità semantica tra aziende.",
        "columns": {
            "id": "Identificativo interno.",
            "ticker": "Azienda (riferimento a companies).",
            "model_name": "Modello di embedding usato (es. openai-text-embedding-3-small).",
            "embedding_vector": "Il vettore.",
            "dimension": "Lunghezza del vettore (1536, 384…).",
            "created_at": "Creazione.",
            "updated_at": "Ultimo aggiornamento.",
        },
    },
    "company_correlation_matrix": {
        "description": "Cache della matrice di similarità tra aziende calcolata dagli embedding, una per modello.",
        "columns": {
            "id": "Identificativo interno.",
            "model_name": "Modello di embedding: una matrice per modello.",
            "tickers": "Elenco ordinato dei ticker (righe/colonne della matrice).",
            "matrix_data": "La matrice come JSON (array di array).",
            "calculated_at": "Quando è stata calcolata.",
            "companies_count": "Numero di aziende nella matrice.",
        },
    },
    "ticker_cross_diffused_sentiment": {
        "description": "Sentiment giornaliero per ticker 'diffuso' dalle aziende simili: il sentiment di un ticker "
                       "influenza quelli correlati oltre una soglia di similarità.",
        "columns": {
            "id": "Identificativo interno.",
            "ticker": "Ticker.",
            "date": "Giorno.",
            "model_name": "Modello di embedding usato per la similarità.",
            "weighted_sentiment_cross_diffused": "Sentiment pesato diffuso dai ticker correlati.",
            "correlation_threshold": "Similarità minima per considerare due aziende correlate.",
            "time_decay_days": "Finestra/decadimento temporale in giorni.",
            "calculated_at": "Quando è stato calcolato.",
        },
    },
    "ticker_decayed_sentiment": {
        "description": "Sentiment giornaliero per ticker con decadimento esponenziale nel tempo (le notizie recenti pesano di più).",
        "columns": {
            "id": "Identificativo interno.",
            "ticker": "Ticker.",
            "date": "Giorno.",
            "weighted_sentiment_decayed": "Sentiment pesato con decadimento.",
            "half_life_days": "Emivita: dopo quanti giorni una notizia pesa la metà.",
            "lookback_days": "Quanti giorni indietro si considerano.",
            "calculated_at": "Quando è stato calcolato.",
        },
    },
    "stock_prices": {
        "description": "Prezzi giornalieri (chiusura e volume) scaricati da Alpha Vantage quando servono e salvati "
                       "per non richiamare l'API. Archiviati su MotherDuck.",
        "columns": {
            "ticker": "Ticker (chiave insieme a price_date).",
            "price_date": "Giorno di borsa.",
            "close": "Prezzo di chiusura.",
            "volume": "Volume scambiato.",
            "updated_at": "Ultimo aggiornamento della riga.",
        },
    },
    "job_executions": {
        "description": "Storico dei job (Scheduler, console, admin, News Lab). È la pagina Job Executions.",
        "columns": {
            "id": "Identificativo dell'esecuzione.",
            "job_name": "Nome del job (english_news_collector, archive_job, prune_old_news…).",
            "trigger_source": "Chi l'ha lanciato: scheduler, manual, news_lab.",
            "started_at": "Inizio.",
            "finished_at": "Fine.",
            "duration_seconds": "Durata in secondi.",
            "status": "running, completed, error, timeout.",
            "num_days": "Giorni coperti (solo coverage_ingestion).",
            "max_minutes": "Tempo massimo concesso (solo coverage_ingestion).",
            "articles_found": "Articoli trovati.",
            "articles_inserted": "Articoli nuovi salvati.",
            "articles_skipped": "Articoli già presenti (duplicati).",
            "topics_completed": "Temi completati (solo coverage_ingestion).",
            "tickers_completed": "Ticker completati (solo coverage_ingestion).",
            "error_message": "Errore, se fallito.",
            "summary_message": "Riepilogo leggibile.",
            "extra_metrics": "JSON con dettagli extra (feed, ticker, errori dei feed…).",
        },
    },
}
