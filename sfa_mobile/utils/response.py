def success(data=None, message=None):
	return {"status": "success", "data": data, "message": message}


def exists(data=None, message=None):
	return {"status": "exists", "data": data, "message": message}


def conflict(data=None, message=None):
	return {"status": "conflict", "data": data, "message": message}


def rejected(data=None, message=None):
	return {"status": "rejected", "data": data, "message": message}
