storage "file" {
  path = "/openbao/file"
}

listener "tcp" {
  address     = "0.0.0.0:8200"
  # Lab default. In production terminate TLS here with the DC's internal CA.
  tls_disable = 1
}

api_addr     = "http://openbao:8200"
disable_mlock = true
ui            = true
