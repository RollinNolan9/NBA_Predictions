# Rebuilds everything through yesterday's games:
#   Rscript rebuild.R
# Settings are in config.yml.

args <- commandArgs(trailingOnly = FALSE)
script <- sub("^--file=", "", grep("^--file=", args, value = TRUE))
if (length(script) == 1) setwd(dirname(normalizePath(script)))

source("renv/activate.R")
renv::restore(prompt = FALSE)

quarto::quarto_render("NBA Elo Code.qmd")
