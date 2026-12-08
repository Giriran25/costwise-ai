from fastapi import FastAPI

app = FastAPI(
    title="CostWise AI",
    description="An AI-powered HR reimbursement assistant that provides policy-grounded answers while optimizing LLM costs.",
    version="1.0.0"
)


@app.get("/", tags=["General"])
def read_root():
    return {
        "message": "Welcome to CostWise AI!",
        "description": "Your intelligent HR reimbursement assistant is running.",
        "documentation": "/docs"
    }


@app.get("/health", tags=["Health"])
def health_check():
    return {
        "status": "healthy",
        "service": "CostWise AI"
    }