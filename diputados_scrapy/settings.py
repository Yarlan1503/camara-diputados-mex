"""Scrapy settings for diputados_scrapy project."""

BOT_NAME = "diputados_scrapy"
SPIDER_MODULES = ["diputados_scrapy.spiders"]
NEWSPIDER_MODULE = "diputados_scrapy.spiders"

# --- scrapy-impersonate (curl_cffi TLS fingerprinting) ---
TWISTED_REACTOR = "twisted.internet.asyncioreactor.AsyncioSelectorReactor"

DOWNLOAD_HANDLERS = {
    "http": "scrapy_impersonate.ImpersonateDownloadHandler",
    "https": "scrapy_impersonate.ImpersonateDownloadHandler",
}

DOWNLOADER_MIDDLEWARES = {
    "scrapy_impersonate.RandomBrowserMiddleware": 1000,
}

# Sin UA propio — curl_cffi genera el correcto según el browser impersonado
USER_AGENT = ""

# Throttle conservador para no triggerar rate limiting
ROBOTSTXT_OBEY = False
DOWNLOAD_TIMEOUT = 30
COOKIES_ENABLED = True
DOWNLOAD_DELAY = 0.5
CONCURRENT_REQUESTS_PER_DOMAIN = 8
CONCURRENT_REQUESTS = 16
AUTOTHROTTLE_ENABLED = False

# Retry con backoff
RETRY_ENABLED = True
RETRY_TIMES = 3
RETRY_HTTP_CODES = [429, 500, 502, 503, 504]

# Pipeline
ITEM_PIPELINES = {
    "diputados_scrapy.pipelines.DiputadosSQLitePipeline": 300,
}

# Output
LOG_LEVEL = "INFO"
